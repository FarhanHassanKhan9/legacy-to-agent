"""The voice pipeline: caller audio -> STT -> LLM (with gateway tools) -> TTS -> caller."""

from __future__ import annotations

import os
from typing import Any

from fastapi import WebSocket
from loguru import logger
from pipecat.adapters.llm.schemas.function_schema import FunctionSchema
from pipecat.adapters.llm.schemas.tools_schema import ToolsSchema
from pipecat.audio.vad.silero import SileroVADAnalyzer
from pipecat.frames.frames import EndWorkerFrame, FunctionCallResultProperties, TTSSpeakFrame
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.worker import PipelineParams, PipelineWorker
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import (
    LLMContextAggregatorPair,
    LLMUserAggregatorParams,
)
from pipecat.services.llm_service import FunctionCallParams
from pipecat.transports.websocket.fastapi import FastAPIWebsocketParams, FastAPIWebsocketTransport
from pipecat.workers.runner import WorkerRunner

from .prompt import GREETING, build_system_prompt
from .serializer import WIRE_SAMPLE_RATE, BridgeFrameSerializer
from .tools import TOOL_SPECS, CallSession, GatewayClient, Tools, record_call_end


def env(name: str, default: str | None = None) -> str | None:
    value = os.getenv(name, default)
    return value if value else default


def make_stt():
    from pipecat.services.deepgram.stt import DeepgramSTTService

    return DeepgramSTTService(api_key=env("DEEPGRAM_API_KEY"))


def make_llm(system_prompt: str):
    provider = env("LLM_PROVIDER", "openai")
    if provider == "groq":
        from pipecat.services.groq.llm import GroqLLMService

        return GroqLLMService(
            api_key=env("GROQ_API_KEY"),
            settings=GroqLLMService.Settings(model=env("GROQ_MODEL", "openai/gpt-oss-120b"),
                                             system_instruction=system_prompt),
        )
    if provider == "anthropic":
        from pipecat.services.anthropic.llm import AnthropicLLMService

        kwargs: dict[str, Any] = {"system_instruction": system_prompt}
        if env("ANTHROPIC_MODEL"):
            kwargs["model"] = env("ANTHROPIC_MODEL")
        return AnthropicLLMService(api_key=env("ANTHROPIC_API_KEY"), settings=AnthropicLLMService.Settings(**kwargs))
    from pipecat.services.openai.llm import OpenAILLMService

    return OpenAILLMService(
        api_key=env("OPENAI_API_KEY"),
        settings=OpenAILLMService.Settings(model=env("OPENAI_MODEL", "gpt-4.1"), system_instruction=system_prompt),
    )


def make_tts():
    provider = env("TTS_PROVIDER", "cartesia")
    if provider == "elevenlabs":
        from pipecat.services.elevenlabs.tts import ElevenLabsTTSService

        return ElevenLabsTTSService(api_key=env("ELEVENLABS_API_KEY"),
                                    settings=ElevenLabsTTSService.Settings(voice=env("ELEVENLABS_VOICE_ID")))
    from pipecat.services.cartesia.tts import CartesiaTTSService

    return CartesiaTTSService(
        api_key=env("CARTESIA_API_KEY"),
        settings=CartesiaTTSService.Settings(voice=env("CARTESIA_VOICE_ID", "86e30c1d-714b-4074-a1f2-1cb6b552fb49")),
    )


def build_tools_schema(tools: Tools, llm) -> ToolsSchema:
    """Wrap each plain tool as a Pipecat function, adding call-control behaviour for transfers and hangups."""

    def make_handler(name: str):
        async def handler(params: FunctionCallParams) -> None:
            logger.info(f"tool {name} {dict(params.arguments)}")
            result = await tools.run(name, dict(params.arguments))
            if not tools.session.ending:
                await params.result_callback(result)
                return
            # Transfers and hangups: say the fixed closing line (if any), then end the pipeline
            # gracefully so the line finishes playing before the bridge acts.
            await params.result_callback(result, properties=FunctionCallResultProperties(run_llm=False))
            if result.get("say"):
                await params.llm.push_frame(TTSSpeakFrame(result["say"]))
            await params.llm.push_frame(EndWorkerFrame())

        return handler

    return ToolsSchema(standard_tools=[
        FunctionSchema(name=s["name"], description=s["description"], properties=s["properties"],
                       required=s["required"], handler=make_handler(s["name"]))
        for s in TOOL_SPECS
    ])


async def run_call(websocket: WebSocket, session: CallSession, gateway: GatewayClient) -> None:
    serializer = BridgeFrameSerializer(session)
    transport = FastAPIWebsocketTransport(
        websocket=websocket,
        params=FastAPIWebsocketParams(
            audio_in_enabled=True,
            audio_out_enabled=True,
            add_wav_header=False,
            serializer=serializer,
            session_timeout=int(env("MAX_CALL_SECONDS", "900")),
        ),
    )
    tools = Tools(gateway, session)
    llm = make_llm(build_system_prompt(session.caller))
    context = LLMContext(tools=build_tools_schema(tools, llm))
    user_aggregator, assistant_aggregator = LLMContextAggregatorPair(
        context, user_params=LLMUserAggregatorParams(vad_analyzer=SileroVADAnalyzer())
    )

    pipeline = Pipeline([
        transport.input(),
        make_stt(),
        user_aggregator,
        llm,
        make_tts(),
        transport.output(),
        assistant_aggregator,
    ])
    worker = PipelineWorker(
        pipeline,
        params=PipelineParams(
            audio_in_sample_rate=WIRE_SAMPLE_RATE,
            audio_out_sample_rate=WIRE_SAMPLE_RATE,
            enable_metrics=True,
            enable_usage_metrics=True,
        ),
    )
    runner = WorkerRunner(handle_sigint=False)

    @transport.event_handler("on_client_connected")
    async def on_connected(transport, client):
        logger.info(f"call {session.call_id} started (caller {'known' if session.caller else 'unknown'})")
        # The greeting is fixed text: no model latency on the first words the caller hears.
        await worker.queue_frames([TTSSpeakFrame(GREETING)])

    @transport.event_handler("on_client_disconnected")
    async def on_disconnected(transport, client):
        logger.info(f"call {session.call_id} ended: {session.outcome}; tools used: {[t['tool'] for t in session.tool_log]}")
        await record_call_end(gateway, session)
        await runner.cancel()

    await runner.add_workers(worker)
    await runner.run()

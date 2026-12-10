"""Wire format between the voice agent and the telephony bridge.

Bridge -> agent: one JSON "start" message (handled by the server before the pipeline starts),
then binary frames of 8 kHz 16-bit mono PCM, plus JSON control messages.
Agent -> bridge: binary 8 kHz PCM, plus JSON {"type": "clear" | "hangup" | "transfer", ...}.
"""

from __future__ import annotations

import json

from loguru import logger
from pipecat.frames.frames import (
    AudioRawFrame,
    CancelFrame,
    EndFrame,
    Frame,
    InputAudioRawFrame,
    InterruptionFrame,
    OutputTransportMessageFrame,
    OutputTransportMessageUrgentFrame,
)
from pipecat.serializers.base_serializer import FrameSerializer

from .tools import CallSession

WIRE_SAMPLE_RATE = 8000


class BridgeFrameSerializer(FrameSerializer):
    def __init__(self, session: CallSession) -> None:
        super().__init__(FrameSerializer.InputParams(audio_in_sample_rate=WIRE_SAMPLE_RATE,
                                                     audio_out_sample_rate=WIRE_SAMPLE_RATE))
        self.session = session
        self._ended = False

    async def serialize(self, frame: Frame) -> str | bytes | None:
        if isinstance(frame, (EndFrame, CancelFrame)):
            if self._ended:
                return None
            self._ended = True
            # The bridge plays out any queued audio, then acts on this.
            return json.dumps(self.session.end_action)
        if isinstance(frame, InterruptionFrame):
            await self._reset_audio_out()
            return json.dumps({"type": "clear"})
        if isinstance(frame, AudioRawFrame):
            data = await self._resample_audio_out(frame)
            return data or None
        if isinstance(frame, (OutputTransportMessageFrame, OutputTransportMessageUrgentFrame)):
            if self.should_ignore_frame(frame):
                return None
            return json.dumps(frame.message)
        return None

    async def deserialize(self, data: str | bytes) -> Frame | None:
        if isinstance(data, bytes):
            audio = await self._resample_audio_in(data)
            if not audio:
                return None
            return InputAudioRawFrame(audio=audio, num_channels=1, sample_rate=self._sample_rate)
        try:
            msg = json.loads(data)
        except json.JSONDecodeError:
            logger.warning("bridge sent a non-JSON text message")
            return None
        if msg.get("type") == "stop":
            # Caller hung up. The bridge closes the socket next, which ends the pipeline.
            self.session.ending = True
        return None

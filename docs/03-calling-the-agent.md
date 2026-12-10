# Calling the agent from your laptop

This guide gets you from zero to talking to Ava on a phone call. No telephony knowledge needed.

You will run Northvale's phone system (Asterisk) in Docker, and use a **softphone** (a phone app on
your computer) to call it. Nothing touches the real phone network, and it costs nothing beyond the AI
API usage.

## 1. Add your API keys

Copy `.env.example` to `.env` (if you haven't already) and fill in:

| Setting | Where to get it |
|---|---|
| `DEEPGRAM_API_KEY` | deepgram.com: speech-to-text |
| `OPENAI_API_KEY` (or `ANTHROPIC_API_KEY` with `LLM_PROVIDER=anthropic`) | the language model |
| `CARTESIA_API_KEY` (or `ELEVENLABS_API_KEY` + `ELEVENLABS_VOICE_ID` with `TTS_PROVIDER=elevenlabs`) | text-to-speech |

Never commit `.env`. It is already in `.gitignore`.

## 2. Start everything

```bash
docker compose up --build
```

Check the agent sees its keys: open http://localhost:7860/readyz. It should say `"ready": true`.
If it says `false`, it lists which key is missing. Calls still connect, but go straight to a
"dispatcher" instead of the AI.

## 3. Install a softphone

Any SIP softphone works. Free options:
- **Windows:** MicroSIP (microsip.org)
- **Mac / Windows / Linux:** Zoiper 5 Free (zoiper.com)

## 4. Add an account in the softphone

| Field | Value |
|---|---|
| Username / user / extension | `1001` |
| Password | the `SIP_PASSWORD` from your `.env` (default `northvale-dev`) |
| Domain / server / host | `127.0.0.1:5060` |
| Transport | UDP |

The softphone should show the account as registered (often a green dot).
To confirm from the PBX side: `docker compose exec pbx asterisk -rx "pjsip show contacts"`.

## 5. Call

Dial **100**. Ava answers. Try:
- "My AC is blowing warm air, I'm in 78727." She checks the area, offers times, and books.
- "How much is a drain cleaning in Dallas, 75201?" She reads the price from the live price book.
- "I smell gas in the kitchen." She tells you to get out and call 911, then transfers you to on-call.
- "Can I talk to a person?" She transfers you to a dispatcher.

Check a booking landed in the legacy system:
`curl -H "Authorization: Bearer dev-token" "localhost:8000/v1/bookings?phone=5125550001"`

## 6. (Optional) Be the on-call tech or the dispatcher

Add a second softphone account with username `2001` (on-call technician) or `3001` (dispatcher),
same password and server. Transfers from Ava will ring that account.

## Troubleshooting

| Problem | Fix |
|---|---|
| Softphone won't register | Check `docker compose ps` shows `pbx` running, and the password matches `.env`. Allow the softphone through your firewall. |
| Call connects but you hear nothing, or Ava can't hear you | One-way audio is almost always the media address. If the softphone is on another device, set `EXTERNAL_IP` in `.env` to your computer's LAN IP and restart `pbx`. |
| You hear "one moment please" straight away | The agent isn't reachable or has no keys. Check http://localhost:7860/readyz and `docker compose logs agent`. |
| Long silence before Ava speaks | Check `docker compose logs agent` for errors from the speech or model providers (bad key, no credit). |

## Testing the phone path without any keys

```bash
make call-test
```

This swaps the AI for a test agent that echoes your audio and then transfers you. It proves the
PBX → bridge → agent → PBX path works. The same test runs on every push in CI.

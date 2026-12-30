# Lara live voice on Windows

ParkFlow runs Gemma planning, conversation memory and the Redis-backed Supervisor and specialist workers locally. The authenticated browser streams microphone audio to ParkFlow, which connects to your private ElevenLabs Speech Engine. ElevenLabs manages speech detection, turn-taking and streamed speech output. Its upstream SDK cancels a response handler on a new turn. The browser drops queued audio on interruption and requests browser echo cancellation and noise suppression.

Gemma 4 26B remains the configured reasoning model. Lara chooses bounded actions against the current conversation, then ParkFlow validates and executes them. A read can run automatically. A hold, payment or cancellation requires a current review and explicit approval. If the connection drops during a confirmed operation, use My bookings to verify the authoritative outcome before trying again.

## Setup

Use your existing project folder configuration or create a private `.env` at the root. Keep the model and key values local.

```env
GEMMA_MODE=kaggle
GEMMA_BASE_URL=https://YOUR-CURRENT-GEMMA-TUNNEL/v1
GEMMA_MODEL=gemma-4-26b-a4b-it
GEMMA_API_KEY=YOUR-GEMMA-BEARER-KEY
LARA_LIVE_VOICE=true
ELEVENLABS_API_KEY=YOUR-ELEVENLABS-KEY
```

Use the actual model alias if yours differs. The ElevenLabs key needs permission to manage the Speech Engine for the setup command and to start authenticated voice sessions. Request a voice ID that your workspace can use. Start Docker Desktop for the worker profile.

1. Run the standard launcher once if you need it to create your virtual environment and private config. Install the optional voice dependencies with `.\.venv\Scripts\python.exe -m pip install -r deployment/requirements-live-voice.txt`.
2. In a second PowerShell window, run `.\.venv\Scripts\python.exe -m uvicorn scripts.lara_voice_ingress:app --host 127.0.0.1 --port 8099`.
3. From another terminal, point your HTTPS tunnel at **8099**. For example, run `cloudflared tunnel --url http://127.0.0.1:8099` if Cloudflare Tunnel is already installed. The 8099 relay exposes only the provider callback. The customer app and model each have their own address.
4. Run `.\.venv\Scripts\python.exe -m scripts.configure_lara_voice https://YOUR-VOICE-TUNNEL YOUR_VOICE_ID`. Save the printed `ELEVENLABS_SPEECH_ENGINE_ID` in `.env`. With an existing engine ID, this command updates that engine. Update the engine when the voice tunnel changes.
5. Run `.\scripts\start.ps1 -Agents`. Sign in as a customer at `http://127.0.0.1:8000`, open AI assistant, and select **Start conversation**. Grant microphone access once.
6. Use `.\.venv\Scripts\python.exe -m scripts.verify_gemma_bridge --supervisor-contract` to verify the configured model independently.

`LARA_LIVE_VOICE=false` selects the existing browser voice option. Text chat is available in either configuration. Each live session is capped at 10 minutes in the demo. Start a fresh session to continue with the same ParkFlow conversation. Leave the tunnel and both servers running for live sessions.

## Test the voice journey

1. Ask for parking near Hitech City tomorrow around 5 PM. Supply car and duration in a follow-up. Assert that the turn keeps the supplied destination and time.
2. While Lara speaks, ask about the cheaper option. Check that playback stops and the new reply uses the previous options. Use headphones when evaluating background noise or speaker echo.
3. Say “Actually, make it six.” Check the updated arrival and preserved duration. Ask to book a suitable spot. Confirm the reviewed hold with “Confirm hold.”
4. Wait for the sandbox payment review. Say “Confirm sandbox payment” or “Yes, pay it.” Check My bookings for PMS confirmation and the QR credential.
5. Ask whether the payment went through. Ask to cancel the booking from this conversation and review cancellation terms before saying “Confirm cancellation.”
6. Interrupt a slow search and speak a correction. Stop a worker or disconnect the model tunnel and check that Lara reports a failure without claiming a booking succeeded. Retry after restoring the service.

## Architecture and limits

- [Speech Engine](https://elevenlabs.io/docs/overview/capabilities/speech-engine/) provides streaming audio, voice activity detection and turn management with a developer-owned reasoning service. Its interface supplies recognized text to Gemma. This is a managed speech architecture with a separate model.
- [ElevenAgents custom LLM](https://elevenlabs.io/docs/eleven-agents/customization/llm/custom-llm) supports an OpenAI-compatible remote model in the cascade. The documented native Realtime model mode does not support a custom LLM. A native audio-model architecture would trade away Gemma as the primary live reasoning model and would require a separate evaluation.
- [ElevenLabs API pricing](https://elevenlabs.io/pricing/api) lists Speech Engine additional minutes at US$0.08 per minute and burst at US$0.16 per minute when enabled. Included minutes depend on the plan. The setup command disables bursting. Gemma hosting is separate.
- Faster speech feedback cannot shorten the Kaggle tunnel, Gemma inference, or slower worker calls. This release keeps the original model and logs verified-turn latency by duration without logging private text. Measure it with the actual model before raising concurrency or changing providers.
- Cancellation and payment status address the booking tracked in the active conversation. The existing My bookings workflow handles earlier bookings. Facility safety claims require registry evidence. Typed conversation policies and short verified response templates coexist with Gemma planning.
- The opted-in live voice profile is wired for the single-process Windows-local gateway. The browser does not receive the ElevenLabs key or provider signed URL. Provider authentication uses the pinned Python SDK's supported API-key initiation path.
- Local automated coverage can exercise the provider protocol and the PMS-backed workflow. A live microphone, the ElevenLabs account, and the user's Gemma tunnel are necessary to validate real audio quality, recognition, interruption timing, latency and echo control.

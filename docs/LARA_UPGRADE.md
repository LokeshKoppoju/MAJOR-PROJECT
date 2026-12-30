# Lara conversation upgrade

## What caused the original behavior

Typed messages called the conversation manager directly. The live transport could call Gemma's structured planner, but a rejected plan returned to the same manager. The manager matched exact greetings and facility names, then rendered most workflow outcomes with fixed sentences. A valid PMS response could therefore sound scripted even when a model and a live voice session were both functional.

The two supplied project archives were byte-identical. The inspected copy lacked a root .env and its .env.txt had an empty Speech Engine ID. This only describes the uploaded copy. The operator's successful authenticated Gemma probe established model availability for that probe and its Supervisor schema, with no measured voice-turn latency. No operational credentials, configuration values, databases or logs from the upload are included in the release.

## Execution path

Typed chat with live Gemma and authenticated ElevenLabs transcripts enter the same conversation controller. It resolves supported references against the current conversation, or asks Gemma for a typed action. The existing Supervisor and conversation manager validate the action. Discoveries use the existing discovery, availability and recommendation services. In live model mode Lara can try the first two ranked candidates through a separate, bounded, read-only PMS availability check. The PMS enforces vehicle compatibility, interval availability and available charger status when EV is required. The verified recommendation is associated with the active trip and can be used by follow-ups such as “show those spaces.”

The response composer uses bounded conversation history and projected read results. It falls back to the server's reply when model output fails validation. Transaction status and approval wording remain server-owned. A spoken “yes, please” can approve a matching active hold review in the same voice session. Payment still requires separate explicit approval. The existing signed receipts, ownership validation, Safety Layer and Trusted Executor govern commits.

The browser plays ElevenLabs PCM audio when connected and labels browser voice when that mode is selected. Provider interruption clears queued audio. The Interrupt reply button also signals cancellation of the server turn. In-flight synchronous model or specialist work can still finish, and an already authorized commit cannot be undone by stopping playback.

## Files changed

| File | Purpose |
|---|---|
| application/main.py | Routes live-model typed messages into Lara's conversation controller |
| application/lara.py | Shared controller, grounded reference handling, follow-up PMS checks, consent and diagnostics |
| application/conversation_manager.py | Greeting handling, persisted recommendation, evidence-based comparisons and customer-facing facility names |
| application/spoken_selection.py | Address and name matching, ordinal-adjacent references, proximity and comparable-price resolution |
| application/conversation_language.py | Bounded model-based response composition with deterministic fallback |
| application/live_voice.py | Provider relay cancellation and acknowledgement while slow work runs |
| application/static/lara-live.js | Provider status, interrupt control, browser timing measurements |
| application/static/index.html | Browser speech status |
| scripts/evaluate_lara.py | Read-only operator evaluation against the running Windows gateway |
| tests/test_lara_context.py and tests/test_lara_live.py | Context, ambiguity, interruption and approval regression tests |
| MANIFEST.json | Rebuilt release hashes |

## Local verification

Ran the conversation, voice controller, conversational assistant, cross-module PMS and sandbox workflow, browser voice, staging web security, spoken command and conversation browser tests against the local test launcher. The combined run finished with **56 passed and 1 skipped**. The skip was the optional ElevenLabs SDK test. A subsequent focused run of the provider metadata, manual interruption and planner authorization tests finished with **3 passed**, including the newly added manual interruption case. Python compilation and JavaScript syntax passed.

Test launcher and representative commands from the project root:

```text
python scripts/launch_test_services.py
python -m pytest -q tests/test_lara_context.py tests/test_lara_live.py tests/test_conversation_memory.py tests/test_conversational_assistant.py tests/test_cross_module_e2e.py tests/test_voice_browser.py tests/test_staging_web_security.py tests/test_spoken_slot_commands.py tests/test_conversation_browser.py
```

The integration harness set the launcher-generated test configuration in the pytest process for tests that call the gateway in process. The browser run used Playwright and the available Chromium executable. The Gemma decision test injected structured decisions but used actual local HTTP services for availability, hold, sandbox payment and cancellation.

### Observed before and after

Before, from the operator transcript:

> Hii Lara → Where would you like to search, such as Hyderabad, specific coordinates, or your current location?  
> Gachibowli one → Choose a facility below to check its current slots, or tell me what you would like to change.

After, from the local HTTP test stack with two seeded facilities and deterministic planning:

| Input | Observed reply | HTTP turn |
|---|---|---:|
| Hii Lara | Hey, I’m Lara. How can I help? | 12 ms |
| Find EV charging parking in Hyderabad tomorrow at 5 PM for two hours | What type of vehicle will you park—car, SUV, motorcycle, or another supported type? | 26 ms |
| Car | I found 2 matching facilities. The first options are Central Metro Parking, Lakeview Public Parking. Which would you like to check? | 174 ms |
| Which one is closest? | Central Metro Parking has the shortest reported distance. | 14 ms |
| The Central Metro one | The only compatible slot at Central Metro Parking is EV01. Would you like me to prepare its hold? | 72 ms |

The local agent event store recorded discovery and availability TOOL_RESULT events and recommendation RANKED_VERIFIED_CANDIDATES events. These are local execution traces. Redis worker execution and the richer Gemma-generated transcript require a separate live run.

## Run the live evaluation on Windows

1. Back up the installed folder. Copy the release source into the existing installation to keep the private .env, runtime_data and agent profile in place.
2. Keep Docker Desktop, the Kaggle Gemma bridge, the local voice ingress on port 8099, and its public tunnel running. If the voice tunnel changed, update the existing Speech Engine using the setup in [LARA_LIVE_VOICE.md](LARA_LIVE_VOICE.md).
3. Run `.\.venv\Scripts\python.exe -m pip install -r deployment/requirements-live-voice.txt` if the voice dependencies are absent. Start ParkFlow with `.\scripts\start.ps1 -Agents`.
4. Verify Gemma with `.\.venv\Scripts\python.exe -m scripts.verify_gemma_bridge --supervisor-contract`. Run `.\.venv\Scripts\python.exe -m scripts.evaluate_lara --email YOUR_TEST_CUSTOMER` with a clean test conversation. The evaluator asks for the local account password without echoing it and prints the synthetic turns, modes and request durations.
5. Open AI Assistant and choose Start conversation. Wait for the ElevenLabs live status. Repeat the evaluator's turns aloud and interrupt a reply while it is playing. Verify that the next response matches your corrected request.
6. Gateway logs report planning, workflow, composition and completed-turn durations without prompts. The browser Performance timeline reports transcript-to-first-audio, transcript-to-final-response, and interruption-event-to-playback-stop. The first-audio mark includes any spoken acknowledgement. Measuring true speech onset and mouth-to-interruption latency requires a microphone session.

## Remaining limits

ElevenLabs Speech Engine is the existing streaming speech layer around Gemma. The hosted ElevenAgents custom LLM is another cascaded option, and ElevenLabs documents that its Realtime model cannot use a custom LLM. Keeping Speech Engine preserves ParkFlow's reasoning and execution controls. A provider switch, production cost comparison and any latency claim require measurements against the actual deployment.

The release was not tested against the operator's actual Gemma or ElevenLabs accounts. Native audio quality, full interruption timing, noise handling, live model response accuracy and all requested acceptance scenarios remain to be evaluated. The composer is constrained by projected evidence and output checks, but those checks do not prove semantic factuality. Ambiguous or unsupported references can still require clarification. The additional sequential model calls may make voice turns slower on the existing hardware.

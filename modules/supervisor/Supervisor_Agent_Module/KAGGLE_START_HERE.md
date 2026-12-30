# Start here: Gemma + frozen Supervisor in Kaggle

1. Extract this module so `/kaggle/working/Supervisor_Agent_Module` exists.
2. Install the module's dependencies:

   `!pip install -r /kaggle/working/Supervisor_Agent_Module/requirements.txt`

3. From that folder, start the already-built llama.cpp server and Supervisor:

   `%cd /kaggle/working/Supervisor_Agent_Module`

   `!python scripts/start_kaggle_services.py`

4. Use the planning API at `http://127.0.0.1:8040/docs` or follow `docs/KAGGLE_GEMMA_CONNECTION.md` for a single connected planning request.

This preserves the frozen Supervisor module and uses its existing `LlamaCppHTTPAdapter`. No module test suites are rerun by the launcher.

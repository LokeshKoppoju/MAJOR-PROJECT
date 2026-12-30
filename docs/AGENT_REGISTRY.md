> Earlier module notes. See [current architecture](FINAL_ARCHITECTURE.md) and [setup](DEPLOYMENT_GUIDE.md) for this release.

# Independent registry v1

`application/agent_platform/contracts.py` is the registry source. Four independent process roles: supervisor (delegate discovery, finish), search (search), availability (check availability), recommendation (rank, optional single recheck). Role-specific prompts and strict Decision JSON are validated at each model call. Other preexisting agent-labelled role handlers are not independent workers. The task graph is limited to four initial tasks and one optional delegated availability task. Model output does not authorize a tool.

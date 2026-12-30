"""Check all local services and the three published app boundaries."""
from urllib.request import ProxyHandler, Request, build_opener

SERVICES = (8001, 8002, 8010, 8003, 8000, 3001, 3002)
EDGES = {"customer": (18000, 8000), "agency": (13001, 3001), "admin": (13002, 3002)}


def main():
    opener = build_opener(ProxyHandler({}))
    ports = (*SERVICES, *(edge[0] for edge in EDGES.values()))
    for port in ports:
        try:
            request = Request(f"http://127.0.0.1:{port}/health")
            with opener.open(request, timeout=.4) as response:
                if response.status != 200:
                    return 1
        except OSError:
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

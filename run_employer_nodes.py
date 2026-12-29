"""
run_employer_nodes.py — starts each approved employer's connector API as a real web server.

    python run_employer_nodes.py          all three: ORB on 8101, VLX on 8102, ECV on 8103
    python run_employer_nodes.py ORB      just one

Then open  http://127.0.0.1:8101/docs  in a browser to see and try the API
(click "Authorize" and paste ORB's key from data/authentiq_secrets/connector_api_keys.json).
Stop with Ctrl+C.

Each employer runs in its own process, as each company would run its own server.
"""
import sys
from multiprocessing import Process

import uvicorn

import config


def run_one_node(company_code: str) -> None:
    from employer_node.connector_api import create_app      # imported here so each process builds its own app
    uvicorn.run(create_app(company_code), host=config.CONNECTOR_HOST,
                port=config.CONNECTOR_PORTS[company_code], log_level="warning")


def employer_node_servers() -> list[tuple]:
    """(target, arguments, health URL) for each employer API, for shared.servers.start_servers()."""
    return [(run_one_node, (company_code,), f"http://{config.CONNECTOR_HOST}:{port}/health")
            for company_code, port in config.CONNECTOR_PORTS.items()]


def main():
    company_codes = sys.argv[1:] or list(config.CONNECTOR_PORTS)
    processes = [Process(target=run_one_node, args=(company_code,), name=company_code) for company_code in company_codes]
    for process in processes:
        process.start()
        print(f"   {process.name} connector: http://{config.CONNECTOR_HOST}:{config.CONNECTOR_PORTS[process.name]}/docs")
    print("Running. Press Ctrl+C to stop.")
    try:
        for process in processes:
            process.join()
    except KeyboardInterrupt:
        for process in processes:
            process.terminate()


if __name__ == "__main__":       # required on Windows for multiprocessing
    main()

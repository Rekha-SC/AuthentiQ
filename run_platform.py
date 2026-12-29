"""
run_platform.py — STEP 8b: start the whole platform as real web servers.

Run after setup_accounts.py:
    python run_platform.py

    employer APIs  http://127.0.0.1:8101-8103   (one process per employer)
    API gateway    http://127.0.0.1:8000/docs   (checks the JWT access token on every call)
    BFF            http://127.0.0.1:8001/docs   (the only server the HR browser talks to)

Request path:  browser --cookie--> BFF --Bearer JWT--> gateway --API key + consent token--> employer
Stop with Ctrl+C.
"""
import os
from pathlib import Path

import uvicorn

import config
from run_employer_nodes import employer_node_servers
from shared.servers import start_servers, stop_servers


def run_gateway(database_path: Path, port: int) -> None:
    from authentiq.employer_client import EmployerConnectorClient    # imported inside: each process builds its own
    from authentiq.gateway import create_gateway_app
    from authentiq.hr_report import write_hr_report
    from tamper_cnn.locators import load_cnn_locator
    employer_clients = {company_code: EmployerConnectorClient(company_code) for company_code in config.CONNECTOR_PORTS}
    tamper_locator = load_cnn_locator()           # None until the CNN is trained: checks then run without a heatmap
    print(f"   Gateway: tamper CNN {'loaded' if tamper_locator else 'not trained yet (no heatmaps)'}; HR reports by "
          f"{'Claude' if os.environ.get(config.LLM_API_KEY_VARIABLE) else 'template (no ANTHROPIC_API_KEY set)'}")
    uvicorn.run(create_gateway_app(database_path, employer_clients.get, tamper_locator=tamper_locator,
                                   report_writer=write_hr_report),
                host=config.CONNECTOR_HOST, port=port, log_level="warning")


def run_bff(database_path: Path, port: int, gateway_port: int) -> None:
    import httpx
    from authentiq.bff import create_bff_app
    gateway_client = httpx.Client(base_url=f"http://{config.CONNECTOR_HOST}:{gateway_port}", timeout=30)
    uvicorn.run(create_bff_app(database_path, gateway_client), host=config.CONNECTOR_HOST, port=port,
                log_level="warning")


def platform_servers(database_path: Path = config.AUTHENTIQ_DB, gateway_port: int = config.GATEWAY_PORT,
                     bff_port: int = config.BFF_PORT) -> list[tuple]:
    """Employer APIs first, then the gateway, then the BFF: each needs the one before it."""
    return employer_node_servers() + [
        (run_gateway, (database_path, gateway_port), f"http://{config.CONNECTOR_HOST}:{gateway_port}/health"),
        (run_bff, (database_path, bff_port, gateway_port), f"http://{config.CONNECTOR_HOST}:{bff_port}/health"),
    ]


def main():
    started_processes = start_servers(platform_servers())
    print("AuthentiQ platform running:")
    print(f"   BFF (HR portal backend)  http://{config.CONNECTOR_HOST}:{config.BFF_PORT}/docs")
    print(f"   API gateway              http://{config.CONNECTOR_HOST}:{config.GATEWAY_PORT}/docs")
    print(f"   Employer APIs            ports {', '.join(map(str, config.CONNECTOR_PORTS.values()))}")
    print(f"Demo HR logins: {config.HR_ACCOUNTS_FILE.relative_to(config.BASE_DIR)}.  Press Ctrl+C to stop.")
    try:
        for process in started_processes:
            process.join()
    except KeyboardInterrupt:
        stop_servers(started_processes)


if __name__ == "__main__":        # required on Windows for multiprocessing
    main()

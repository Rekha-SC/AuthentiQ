"""
servers.py — start web servers in their own processes and wait until they answer.

Used by run_verification_demo.py (employer APIs), run_platform.py (employer APIs,
gateway, BFF) and check_security.py (a real end-to-end test over HTTP).
A server that is already running is reused, not started twice.
"""
import time
from multiprocessing import Process

import httpx

SERVER_START_TIMEOUT_SECONDS = 30


def is_up(health_url: str) -> bool:
    try:
        return httpx.get(health_url, timeout=1).status_code == 200
    except httpx.HTTPError:
        return False


def start_servers(servers: list[tuple]) -> list[Process]:
    """servers = [(target_function, arguments, health_url), ...]. Returns the processes it started."""
    started = [Process(target=target, args=arguments, daemon=True)
               for target, arguments, health_url in servers if not is_up(health_url)]
    for process in started:
        process.start()
    deadline = time.monotonic() + SERVER_START_TIMEOUT_SECONDS
    while not all(is_up(health_url) for _, _, health_url in servers):
        if time.monotonic() > deadline:
            stop_servers(started)
            raise RuntimeError("Servers did not start: " + ", ".join(url for _, _, url in servers if not is_up(url))
                               + ". Is the port already used by another program?")
        time.sleep(0.3)
    return started


def stop_servers(processes: list[Process]) -> None:
    for process in processes:
        process.terminate()
        process.join()

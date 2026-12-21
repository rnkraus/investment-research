"""Use the published browser authority over the isolated Compose network."""

import os

import httpx2


def web_client(*, timeout: float) -> httpx2.Client:
    port = int(os.environ["INVESTMENT_RESEARCH_WEB_PORT"])
    host = "127.0.0.1" if port == 80 else f"127.0.0.1:{port}"
    return httpx2.Client(
        base_url="http://web:3000",
        headers={"Host": host, "Origin": f"http://{host}", "X-Research-Request": "1"},
        timeout=timeout,
        trust_env=False,
    )

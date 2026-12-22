"""Spouští API přes HTTP, HTTPS nebo přes oba protokoly současně.

Proměnné prostředí:
  HTTP_PORT     port pro HTTP, výchozí 8000; hodnota "off" HTTP vypne
  HTTPS_PORT    port pro HTTPS, výchozí 8443
  SSL_CERTFILE  certifikát ve formátu PEM, ideálně celý řetězec (fullchain)
  SSL_KEYFILE   privátní klíč ve formátu PEM

HTTPS se zapne, když jsou nastavené SSL_CERTFILE i SSL_KEYFILE.
"""
import asyncio
import contextlib
import os
import signal

import uvicorn
from uvicorn.server import HANDLED_SIGNALS

from main import app

HOST = os.getenv("HOST", "0.0.0.0")
STARTUP_FAILURE = 3


class Server(uvicorn.Server):
    # Uvicorn by při každém spuštění přepsal obsluhu signálů a při ukončení by zastavil
    # jen poslední spuštěný server. Signály proto obsluhuje serve_all() pro všechny najednou.
    @contextlib.contextmanager
    def capture_signals(self):
        yield


def read_port(name, default):
    value = os.getenv(name, default).strip()
    if not value.isascii() or not value.isdecimal() or not 0 < int(value) < 65536:
        raise SystemExit(f"{name} musí být číslo portu 1–65535, nikoli {value!r}")
    return int(value)


def build_configs():
    listeners = []
    if os.getenv("HTTP_PORT", "").strip().lower() != "off":
        listeners.append({"port": read_port("HTTP_PORT", "8000")})

    certfile = os.getenv("SSL_CERTFILE", "").strip()
    keyfile = os.getenv("SSL_KEYFILE", "").strip()
    if certfile or keyfile:
        if not (certfile and keyfile):
            raise SystemExit("Pro HTTPS nastavte SSL_CERTFILE i SSL_KEYFILE")
        listeners.append({
            "port": read_port("HTTPS_PORT", "8443"), "ssl_certfile": certfile, "ssl_keyfile": keyfile,
        })

    if not listeners:
        raise SystemExit("HTTP je vypnuté (HTTP_PORT=off) a pro HTTPS chybí SSL_CERTFILE a SSL_KEYFILE")
    if len({listener["port"] for listener in listeners}) < len(listeners):
        raise SystemExit("HTTP_PORT a HTTPS_PORT musí být různé porty")

    configs = []
    for index, listener in enumerate(listeners):
        # Startup a shutdown aplikace (lifespan) proběhnou jen jednou, i když ji obsluhují dva servery.
        config = uvicorn.Config(app, host=HOST, lifespan="auto" if index == 0 else "off", **listener)
        try:
            config.load()
        except OSError as error:
            raise SystemExit(f"Nelze načíst certifikát nebo klíč pro HTTPS: {error}") from None
        configs.append(config)
    return configs


async def serve_all(configs):
    servers = [Server(config) for config in configs]

    def stop(sig, frame):
        for server in servers:
            server.handle_exit(sig, frame)

    for sig in HANDLED_SIGNALS:
        signal.signal(sig, stop)

    tasks = [asyncio.create_task(server.serve()) for server in servers]
    # Když jeden server skončí, například kvůli chybě při startu, zastaví se i ostatní.
    await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    for server in servers:
        server.should_exit = True
    await asyncio.gather(*tasks)
    return all(server.started for server in servers)


def main():
    if not asyncio.run(serve_all(build_configs())):
        raise SystemExit(STARTUP_FAILURE)


if __name__ == "__main__":
    main()

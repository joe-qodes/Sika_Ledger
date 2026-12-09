"""A simulated CLIENT app (e.g. a merchant's backend) that receives our webhooks (Bit 11).

It does what every webhook receiver should:
  1. verify the signature over the RAW body, before parsing anything;
  2. ignore events it has already processed (by Sika-Event-Id): delivery is at least once;
  3. answer 2xx quickly.

For tests, PUT /_config makes it misbehave: answer 500, redirect, or be slow.

Run on its own:  python -m provider_sim.client_app --port 9100 --secret whsec_...
"""

import argparse
import asyncio
import json

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel

from webhooks import signing


class ReceiverConfig(BaseModel):
    secret: str = ""
    status_code: int = 200
    delay_ms: int = 0
    redirect_to: str | None = None


def create_client_app() -> FastAPI:
    app = FastAPI(title="Simulated client app (webhook receiver)")
    app.state.config = ReceiverConfig()
    app.state.received = []  # every request, valid or not
    app.state.processed = {}  # event id -> event, the client's own "database"

    @app.post("/webhooks")
    async def receive(request: Request):
        config = app.state.config
        body = await request.body()  # raw bytes: verify BEFORE parsing
        record = {"headers": dict(request.headers), "body": body, "verified": False, "error": ""}
        app.state.received.append(record)
        try:
            signing.verify(config.secret, request.headers.get(signing.HEADER, ""), body)
            record["verified"] = True
        except signing.InvalidSignature as error:
            record["error"] = str(error)
            return JSONResponse({"error": "invalid signature"}, status_code=400)

        if config.delay_ms:
            await asyncio.sleep(config.delay_ms / 1000)
        if config.redirect_to:
            return RedirectResponse(config.redirect_to, status_code=302)
        if config.status_code >= 300:
            return JSONResponse({"error": "simulated failure"}, status_code=config.status_code)

        event = json.loads(body)
        duplicate = event["id"] in app.state.processed
        app.state.processed.setdefault(event["id"], event)  # a repeat changes nothing
        if not duplicate:
            print(
                f"webhook {event['type']}: transfer {event['data']['id']} {event['data']['status']}"
            )
        return {"received": True, "duplicate": duplicate}

    @app.put("/_config")
    def set_config(config: ReceiverConfig):
        app.state.config = config
        return config

    return app


def main():
    import uvicorn

    parser = argparse.ArgumentParser(description="Run a simulated webhook receiver.")
    parser.add_argument("--port", type=int, default=9100)
    parser.add_argument("--secret", required=True)
    args = parser.parse_args()
    app = create_client_app()
    app.state.config = ReceiverConfig(secret=args.secret)
    uvicorn.run(app, host="127.0.0.1", port=args.port)


if __name__ == "__main__":
    main()

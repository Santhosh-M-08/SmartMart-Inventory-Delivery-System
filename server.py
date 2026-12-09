
import json
import os
from pathlib import Path, PurePosixPath
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote, urlsplit

from dotenv import load_dotenv
from groq import (
    Groq,
    APIStatusError,
    APIConnectionError,
    APITimeoutError
)


# ==========================================
# CONFIGURATION
# ==========================================

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env")

API_KEY = os.getenv("GROQ_API_KEY", "").strip()

MODEL = "openai/gpt-oss-20b"
PORT = 5500
MAX_BODY = 256 * 1024

SAFE_EXTENSIONS = {
    ".html", ".css", ".js", ".json", ".txt",
    ".png", ".jpg", ".jpeg", ".svg", ".ico",
    ".webp", ".gif", ".woff", ".woff2",
    ".ttf", ".csv"
}

# Use the official Groq SDK instead of urllib.
client = (
    Groq(
        api_key=API_KEY,
        timeout=55.0,
        max_retries=0
    )
    if API_KEY else None
)


class SmartMartHandler(SimpleHTTPRequestHandler):

    def __init__(self, *args, **kwargs):
        super().__init__(
            *args,
            directory=str(ROOT),
            **kwargs
        )

    # ======================================
    # JSON RESPONSES
    # ======================================

    def send_json(self, status, data):
        raw = json.dumps(
            data,
            ensure_ascii=False
        ).encode("utf-8")

        self.send_response(status)

        self.send_header(
            "Content-Type",
            "application/json; charset=utf-8"
        )
        self.send_header("Cache-Control", "no-store")
        self.send_header(
            "X-Content-Type-Options",
            "nosniff"
        )
        self.send_header(
            "Content-Length",
            str(len(raw))
        )

        self.end_headers()
        self.wfile.write(raw)

    # ======================================
    # STATIC FILE SECURITY
    # ======================================

    def static_allowed(self):
        pathname = unquote(
            urlsplit(self.path).path
        )

        if pathname == "/":
            self.path = "/index.html"
            pathname = "/index.html"

        parts = PurePosixPath(pathname).parts

        if any(
            part.startswith(".")
            for part in parts
        ):
            return False

        if pathname.endswith("/"):
            return False

        return (
            Path(pathname).suffix.lower()
            in SAFE_EXTENSIONS
        )

    def do_GET(self):
        if not self.static_allowed():
            self.send_error(404)
            return

        super().do_GET()

    def do_HEAD(self):
        if not self.static_allowed():
            self.send_error(404)
            return

        super().do_HEAD()

    def list_directory(self, path):
        self.send_error(404)
        return None

    # ======================================
    # GROQ API ENDPOINT
    # ======================================

    def do_POST(self):

        if urlsplit(self.path).path != "/api/groq/chat":
            self.send_json(
                404,
                {"error": "Unknown endpoint"}
            )
            return

        # Only allow requests from our website.
        origin = self.headers.get("Origin")

        allowed = {
            f"http://localhost:{PORT}",
            f"http://127.0.0.1:{PORT}"
        }

        if origin and origin not in allowed:
            self.send_json(
                403,
                {"error": "Origin not allowed"}
            )
            return

        # ==================================
        # REQUEST VALIDATION
        # ==================================

        if not self.headers.get(
            "Content-Type", ""
        ).startswith("application/json"):
            self.send_json(
                415,
                {"error": "Expected application/json"}
            )
            return

        try:
            size = int(
                self.headers.get("Content-Length", "0")
            )
        except ValueError:
            size = 0

        if size <= 0 or size > MAX_BODY:
            self.send_json(
                413,
                {"error": "Invalid request size"}
            )
            return

        try:
            body = json.loads(
                self.rfile.read(size)
            )

            messages = body["messages"]
            schema = body.get("schema")

            max_tokens = int(
                body.get("max_tokens", 1100)
            )

            if (
                not isinstance(messages, list)
                or not 1 <= len(messages) <= 16
            ):
                raise ValueError("Invalid messages")

            for msg in messages:
                if (
                    not isinstance(msg, dict)
                    or msg.get("role") not in (
                        "system",
                        "user",
                        "assistant"
                    )
                    or not isinstance(
                        msg.get("content"), str
                    )
                    or len(msg["content"]) > 40000
                ):
                    raise ValueError(
                        "Invalid message entry"
                    )

            if schema is not None and (
                not isinstance(schema, dict)
                or len(json.dumps(schema)) > 20000
            ):
                raise ValueError("Invalid schema")

        except (ValueError, KeyError, TypeError):
            self.send_json(
                400,
                {"error": "Invalid chat request"}
            )
            return

        # ==================================
        # CHECK API KEY
        # ==================================

        if not client:
            self.send_json(
                503,
                {
                    "error":
                    "GROQ_API_KEY is missing from .env"
                }
            )
            return

        # ==================================
        # PREPARE GROQ REQUEST
        # ==================================

        payload = {
            "model": MODEL,
            "messages": messages,
            "stream": False,
            "temperature": 0,
            "include_reasoning": False,
            "reasoning_effort": "low",
            "max_completion_tokens": max(
                400,
                min(max_tokens, 1500)
            )
        }

        # JSON Schema for chatbot intent recognition.
        if schema is not None:
            payload["response_format"] = {
                "type": "json_schema",
                "json_schema": {
                    "name": "smartmart_intent",
                    "strict": True,
                    "schema": schema
                }
            }

        # ==================================
        # CALL GROQ USING OFFICIAL SDK
        # ==================================

        try:
            print(
                f"Calling Groq using official SDK "
                f"({MODEL})..."
            )

            response = (
                client.chat.completions.create(
                    **payload
                )
            )

            content = (
                response.choices[0].message.content
            )

            if (
                not isinstance(content, str)
                or not content.strip()
            ):
                raise ValueError(
                    "Empty model response"
                )

            self.send_json(
                200,
                {"content": content}
            )

            print("Groq request successful.")

        # ==================================
        # API ERRORS
        # ==================================

        except APIStatusError as exc:
            detail = (
                str(exc)
                .replace(API_KEY, "[REDACTED]")
            )[:600]

            print(
                f"Groq API error "
                f"{exc.status_code}: {detail}"
            )

            self.send_json(
                exc.status_code,
                {"error": detail}
            )

        # ==================================
        # CONNECTION ERRORS
        # ==================================

        except (
            APIConnectionError,
            APITimeoutError
        ) as exc:
            print(
                "Groq connection error:",
                type(exc).__name__
            )

            self.send_json(
                502,
                {"error": "Could not connect to Groq"}
            )

        # ==================================
        # INVALID RESPONSE
        # ==================================

        except (
            ValueError,
            IndexError,
            AttributeError,
            TypeError
        ) as exc:
            print(
                "Invalid Groq response:",
                str(exc)
            )

            self.send_json(
                502,
                {"error": "Invalid response from Groq"}
            )


# ==========================================
# START SERVER
# ==========================================

if __name__ == "__main__":

    print(
        f"SmartMart running at "
        f"http://127.0.0.1:{PORT}"
    )

    print(f"Groq model: {MODEL}")

    if API_KEY:
        print("Groq API key loaded.")
    else:
        print("WARNING: GROQ_API_KEY missing.")

    server = ThreadingHTTPServer(
        ("127.0.0.1", PORT),
        SmartMartHandler
    )

    try:
        server.serve_forever()

    except KeyboardInterrupt:
        print("\nStopping SmartMart server...")

    finally:
        server.server_close()

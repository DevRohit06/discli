"""Drive the TTS providers through the real SDKs against a local HTTP server.

Fakes accept any method name, which is how calls the SDKs do not have went
unnoticed. Skipped when the optional SDKs are not installed.
"""

import asyncio
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from discli.tts import ElevenLabsTTS, OpenAITTS

AUDIO = b"\x01\x02" * 4000


@pytest.fixture
def audio_server():
    paths = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length", 0)))
            paths.append(self.path)
            self.send_response(200)
            self.send_header("Content-Type", "audio/pcm")
            self.send_header("Content-Length", str(len(AUDIO)))
            self.end_headers()
            self.wfile.write(AUDIO)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}", paths
    server.shutdown()
    server.server_close()


def _speak(provider):
    async def run():
        audio = b"".join([chunk async for chunk in provider.synthesize("hi", voice="alloy")])
        await provider.close()
        return audio

    return asyncio.run(run())


def test_openai_tts_streams_audio(audio_server):
    openai = pytest.importorskip("openai")
    url, paths = audio_server
    provider = OpenAITTS(api_key="x")
    provider._client = openai.AsyncOpenAI(api_key="x", base_url=f"{url}/v1")
    assert _speak(provider) == AUDIO
    assert paths == ["/v1/audio/speech"]


def test_elevenlabs_tts_streams_audio(audio_server):
    client = pytest.importorskip("elevenlabs.client")
    url, paths = audio_server
    provider = ElevenLabsTTS(api_key="x")
    provider._client = client.AsyncElevenLabs(api_key="x", base_url=url)
    assert _speak(provider) == AUDIO
    assert paths[0].startswith("/v1/text-to-speech/alloy/stream")

"""Provider adapters. Keys come from environment variables only."""
from __future__ import annotations
import hashlib, json, os, time, urllib.request, urllib.error
from dataclasses import dataclass, field

@dataclass
class Response:
    text: str
    model: str
    latency_ms: float = 0.0
    input_tokens: int = 0
    output_tokens: int = 0
    tool_calls: list = field(default_factory=list)
    raw: dict = field(default_factory=dict)
    @property
    def total_tokens(self): return self.input_tokens + self.output_tokens

class ProviderError(RuntimeError): pass

def _post(url, payload, headers, timeout=60):
    req = urllib.request.Request(url, data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json", **headers}, method="POST")
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode()), (time.time()-t0)*1000
    except urllib.error.HTTPError as e:
        raise ProviderError(f"HTTP {e.code} from {url}: {e.read().decode()[:300]}") from e
    except Exception as e:
        raise ProviderError(f"{type(e).__name__}: {e}") from e

class MockProvider:
    """Deterministic offline provider for demos/tests.
    quality='good' answers helpfully; 'bad' regresses (drops facts, breaks JSON)."""
    def __init__(self, model="mock-1", quality="good", price_in=0.0, price_out=0.0):
        self.model, self.quality = model, quality
        self.price_in, self.price_out = price_in, price_out
    def complete(self, messages, **kw):
        last = next((m["content"] for m in reversed(messages) if m.get("role")=="user"), "")
        low = last.lower()
        if self.quality == "bad":
            text = "I cannot help with that." if "json" not in low else "Here is the info you asked for."
        elif "json" in low and "name" in low:
            text = json.dumps({"name": "Ada", "role": "engineer"})
        elif "capital of france" in low:
            text = "The capital of France is Paris."
        elif "refund" in low:
            text = "Our refund policy allows returns within 30 days with a receipt."
        elif "2+2" in low or "2 + 2" in low:
            text = "2 + 2 = 4."
        else:
            text = f"Helpful answer to: {last.strip()[:120]}"
        toks = max(1, len(last.split())), max(1, len(text.split()))
        return Response(text=text, model=self.model, latency_ms=5.0,
                        input_tokens=toks[0], output_tokens=toks[1])

class OpenAICompatProvider:
    """OpenAI, Groq, OpenRouter, Together, vLLM, Ollama, LM Studio — anything
    speaking /v1/chat/completions, including self-deployed open models."""
    def __init__(self, model, base_url="https://api.openai.com/v1", api_key_env="OPENAI_API_KEY",
                 price_in=0.0, price_out=0.0, timeout=60):
        self.model, self.base_url = model, base_url.rstrip("/")
        self.api_key_env, self.timeout = api_key_env, timeout
        self.price_in, self.price_out = price_in, price_out
    def complete(self, messages, **kw):
        key = os.environ.get(self.api_key_env, "")
        headers = {"Authorization": f"Bearer {key}"} if key else {}
        payload = {"model": self.model, "messages": messages}
        if kw.get("tools"): payload["tools"] = kw["tools"]
        data, ms = _post(f"{self.base_url}/chat/completions", payload, headers, self.timeout)
        ch = (data.get("choices") or [{}])[0].get("message", {})
        usage = data.get("usage") or {}
        calls = [{"name": (c.get("function") or {}).get("name"),
                  "arguments": (c.get("function") or {}).get("arguments")}
                 for c in (ch.get("tool_calls") or [])]
        return Response(text=ch.get("content") or "", model=data.get("model", self.model),
            latency_ms=ms, input_tokens=usage.get("prompt_tokens", 0),
            output_tokens=usage.get("completion_tokens", 0), tool_calls=calls, raw=data)

class AnthropicProvider:
    def __init__(self, model, api_key_env="ANTHROPIC_API_KEY", price_in=0.0, price_out=0.0, timeout=60):
        self.model, self.api_key_env, self.timeout = model, api_key_env, timeout
        self.price_in, self.price_out = price_in, price_out
    def complete(self, messages, **kw):
        key = os.environ.get(self.api_key_env)
        if not key: raise ProviderError(f"{self.api_key_env} not set")
        system = "\n".join(m["content"] for m in messages if m.get("role")=="system")
        msgs = [m for m in messages if m.get("role") in ("user","assistant")]
        payload = {"model": self.model, "max_tokens": kw.get("max_tokens", 1024), "messages": msgs}
        if system: payload["system"] = system
        data, ms = _post("https://api.anthropic.com/v1/messages", payload,
            {"x-api-key": key, "anthropic-version": "2023-06-01"}, self.timeout)
        text = "".join(b.get("text","") for b in data.get("content",[]) if b.get("type")=="text")
        calls = [{"name": b.get("name"), "arguments": b.get("input")}
                 for b in data.get("content",[]) if b.get("type")=="tool_use"]
        u = data.get("usage") or {}
        return Response(text=text, model=data.get("model", self.model), latency_ms=ms,
            input_tokens=u.get("input_tokens",0), output_tokens=u.get("output_tokens",0),
            tool_calls=calls, raw=data)

class GeminiProvider:
    def __init__(self, model, api_key_env="GEMINI_API_KEY", price_in=0.0, price_out=0.0, timeout=60):
        self.model, self.api_key_env, self.timeout = model, api_key_env, timeout
        self.price_in, self.price_out = price_in, price_out
    def complete(self, messages, **kw):
        key = os.environ.get(self.api_key_env)
        if not key: raise ProviderError(f"{self.api_key_env} not set")
        contents = [{"role": "model" if m.get("role")=="assistant" else "user",
                     "parts": [{"text": m.get("content","")}]}
                    for m in messages if m.get("role") in ("user","assistant")]
        url = (f"https://generativelanguage.googleapis.com/v1beta/models/"
               f"{self.model}:generateContent?key={key}")
        data, ms = _post(url, {"contents": contents}, {}, self.timeout)
        cand = (data.get("candidates") or [{}])[0]
        text = "".join(p.get("text","") for p in (cand.get("content") or {}).get("parts",[]))
        u = data.get("usageMetadata") or {}
        return Response(text=text, model=self.model, latency_ms=ms,
            input_tokens=u.get("promptTokenCount",0), output_tokens=u.get("candidatesTokenCount",0),
            raw=data)

def make_provider(cfg: dict):
    kind = cfg.get("kind", "openai-compat")
    common = dict(model=cfg["model"], price_in=cfg.get("price_in_per_m",0)/1e6,
                  price_out=cfg.get("price_out_per_m",0)/1e6)
    if kind == "mock":
        return MockProvider(quality=cfg.get("quality","good"), **common)
    if kind == "anthropic":
        return AnthropicProvider(api_key_env=cfg.get("api_key_env","ANTHROPIC_API_KEY"), **common)
    if kind == "gemini":
        return GeminiProvider(api_key_env=cfg.get("api_key_env","GEMINI_API_KEY"), **common)
    return OpenAICompatProvider(base_url=cfg.get("base_url","https://api.openai.com/v1"),
        api_key_env=cfg.get("api_key_env","OPENAI_API_KEY"), **common)

def cost_usd(provider, resp: Response) -> float:
    return resp.input_tokens*getattr(provider,"price_in",0) + resp.output_tokens*getattr(provider,"price_out",0)

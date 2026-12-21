"""Endpoints that speak OpenAI-compatible chat completions.

``openrouter``  base URL https://openrouter.ai/api/v1, key from OPENROUTER_API_KEY
``vercel``      base URL https://ai-gateway.vercel.sh/v1, key from AI_GATEWAY_API_KEY
``gateway``     any compatible endpoint; ``base_url`` and ``api_key_env`` required
``local``       the user's own model server; ``base_url`` required, key optional

The first three are remote and metered, not subscription lanes: every turn is
billed by the gateway to the user's own account. ``local`` is whatever server
the user configured; nothing here checks where it runs or whether it bills.
All run only for an agent whose crew.toml names one
deliberately, with an explicit ``model``. They are never a fallback for a
local CLI, and nothing here picks a model.

What a turn sends: one POST to ``{base_url}/chat/completions`` with the
prompt as a single user message and the model as written. ``effort``, when
set, goes as ``reasoning: {"effort": ...}`` on OpenRouter and as
``reasoning_effort`` elsewhere. No tools are offered, so a gateway agent
cannot run the bus command; its answer text becomes its reply.

Settings come from the agent's crew.toml table (passed to the constructor)
and may be given per turn in ``TurnRequest.options``; ``model`` on the request
wins. Usage is stored exactly as the gateway reports it.

Secrets: crew.toml holds only the *name* of an environment variable. The key
is read at call time, sent only in the Authorization header to base_url
(redirects are refused, never followed), and scrubbed from every error
detail. Plain http is refused except to localhost. ``local`` also accepts it
for private network addresses and ``.local`` names, and ignores proxy settings.

Request and response shapes follow the providers' published quickstarts;
during development they were exercised only against local stub servers.
"""

from __future__ import annotations

import ipaddress
import json
import os
import re
import socket
import urllib.error
import urllib.request
from datetime import datetime, timezone
from datetime import timedelta
from email.utils import parsedate_to_datetime
from urllib.parse import urlparse

from .. import __version__, identity
from .base import (Failure, ProviderStatus, TurnRequest, TurnResult, classify, iso,
                   parse_reset, redact)

FLAVORS = {
    "openrouter": dict(label="OpenRouter", base_url="https://openrouter.ai/api/v1",
                       api_key_env="OPENROUTER_API_KEY"),
    "vercel": dict(label="Vercel AI Gateway", base_url="https://ai-gateway.vercel.sh/v1",
                   api_key_env="AI_GATEWAY_API_KEY"),
    "gateway": dict(label="OpenAI-compatible gateway", base_url=None, api_key_env=None),
    "local": dict(label="Local model server", base_url=None, api_key_env=None),
}
_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}
# Loopback, private, link-local and shared address space.
_LOCAL_NETWORKS = tuple(ipaddress.ip_network(n) for n in (
    "127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16",
    "100.64.0.0/10", "::1/128", "fc00::/7", "fe80::/10"))


def _on_local_network(host: str | None) -> bool:
    """Judged from the configured text alone; names are never resolved."""
    if not host:
        return False
    if host == "localhost" or host.endswith(".local"):
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    return any(address in network for network in _LOCAL_NETWORKS)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Never follow a 3xx: urllib would resend the Authorization header to
    wherever Location points. The 3xx surfaces as an HTTPError instead."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)
# A prompt for the user's own server never goes through a proxy.
_DIRECT = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)


class GatewayProvider:
    """One endpoint. ``config`` is the agent's crew.toml table; a turn's
    ``TurnRequest.options`` may carry the same keys and wins over it."""

    def __init__(self, name: str, config: dict | None = None):
        if name not in FLAVORS:
            raise ValueError(f"unknown gateway {name!r}")
        cfg = dict(config or {})
        self.name = name
        self.label = FLAVORS[name]["label"]
        # A literal key is never kept, not even long enough to show up in repr().
        self.literal_key = cfg.pop("api_key", None) is not None
        self.base_url, self.api_key_env, self.model = self._settings(cfg)

    def __repr__(self) -> str:
        return (f"GatewayProvider({self.name!r}, base_url={self.base_url!r}, "
                f"api_key_env={self.api_key_env!r}, model={self.model!r})")

    def _settings(self, cfg: dict) -> tuple[str | None, str | None, str | None]:
        flavor = FLAVORS[self.name]
        base = (cfg.get("base_url") or flavor["base_url"] or "").rstrip("/") or None
        return base, cfg.get("api_key_env") or flavor["api_key_env"], cfg.get("model")

    def _for_turn(self, req: TurnRequest):
        opts = dict(req.options or {})
        literal = self.literal_key or opts.pop("api_key", None) is not None
        base, env_name, model = self._settings({
            "base_url": opts.get("base_url") or self.base_url,
            "api_key_env": opts.get("api_key_env") or self.api_key_env,
            "model": req.model or opts.get("model") or self.model})
        return literal, base, env_name, model

    # -- checks shared by detect() and run_turn(); no network
    def _problem(self, literal: bool, base: str | None, env_name: str | None,
                 model: str | None, env: dict | None = None) -> Failure | None:
        if literal:
            return Failure("auth", f"{self.name}: refusing a literal api_key in crew.toml; "
                                   "put the key in an environment variable and give its "
                                   "name as api_key_env", None)
        if not base:
            return Failure("unsupported", f"{self.name}: set base_url in crew.toml", None)
        url = urlparse(base)
        local = self.name == "local"
        near = _on_local_network(url.hostname) if local else url.hostname in _LOCAL_HOSTS
        if url.scheme != "https" and not (url.scheme == "http" and near):
            where = "localhost, private addresses and .local names" if local else "localhost"
            return Failure("unsupported", f"{self.name}: base_url must use https "
                                          f"(plain http is allowed only for {where})", None)
        if not env_name and not local:
            return Failure("unsupported", f"{self.name}: set api_key_env in crew.toml "
                                          "(the variable's name, not the key)", None)
        if env_name and not _key(env_name, env):
            return Failure("auth", f"environment variable {env_name} is not set", None)
        if not model:
            return Failure("unsupported", f"{self.name}: needs an explicit model in crew.toml; "
                                          "the bus never picks one", None)
        return None

    def detect(self) -> ProviderStatus:
        # Placeholder model: detect() has no agent, so it checks only whether
        # this configuration could work. Never contacts the gateway.
        problem = self._problem(self.literal_key, self.base_url, self.api_key_env,
                                self.model or "(set per agent)")
        host = urlparse(self.base_url).hostname if self.base_url else None
        if self.name == "local":
            return self._detect_local(problem, host)
        notes = [f"Remote and metered: each turn is billed by {self.label} to your account, "
                 "per use. This is not a subscription. Used only by agents you assign to it, "
                 "never as a fallback.",
                 f"Prompt text is sent to {host or 'the configured endpoint'}.",
                 "Answers as plain text with no tools; its answer is delivered as its reply.",
                 "Checked without contacting the gateway: the key is present and the settings "
                 "are usable, but whether a given agent's model, key or credit works is only "
                 "known when a turn runs. Rate limits are reported when a call is refused."]
        if problem:
            notes.insert(0, f"Not ready: {problem.detail}.")
        return ProviderStatus(
            name=self.name, available=problem is None, binary=None, version=None,
            features={"noninteractive": True, "json_usage": True, "model_flag": True,
                      "effort_flag": True, "metered": True, "remote": True,
                      "sends_mail": False, "capacity_report": False},
            notes=notes)

    def _detect_local(self, problem: Failure | None, host: str | None) -> ProviderStatus:
        notes = ["Configured as your own model server. Tin Can Choir does not check who runs "
                 "it or whether it bills per use. It uses no subscription allowance.",
                 f"Prompt text is sent to {host or 'the configured endpoint'}.",
                 "Answers as plain text with no tools; its answer is delivered as its reply.",
                 "Checked without contacting the server. Start it and load the model yourself."]
        if self.api_key_env and urlparse(self.base_url or "").scheme == "http" \
                and host not in _LOCAL_HOSTS:
            notes.append("The API key is sent unencrypted over plain http.")
        if host and not _on_local_network(host):
            notes.append(f"{host} is not on this computer or a private network. Check whether "
                         "that server bills per use.")
        if problem:
            notes.insert(0, f"Not ready: {problem.detail}.")
        return ProviderStatus(
            name=self.name, available=problem is None, binary=None, version=None,
            features={"noninteractive": True, "json_usage": True, "model_flag": True,
                      "effort_flag": True, "metered": False, "remote": False,
                      "sends_mail": False, "capacity_report": False},
            notes=notes)

    def _body(self, model: str, prompt: str, effort: str | None) -> dict:
        body = {"model": model, "messages": [{"role": "user", "content": prompt}]}
        # Effort is added only when the agent's request sets it; nothing here
        # defaults it (or temperature, max tokens, ...). Field names follow each
        # gateway's published chat-completions docs.
        if effort:
            if self.name == "openrouter":
                body["reasoning"] = {"effort": effort}
            else:
                body["reasoning_effort"] = effort
        return body

    def run_turn(self, req: TurnRequest) -> TurnResult:
        literal, base, env_name, model = self._for_turn(req)
        problem = self._problem(literal, base, env_name, model, req.env)
        if problem:
            return TurnResult(False, "", None, None, problem)
        key = _key(env_name, req.env)
        try:
            return self._post(base, key, model, req)
        except Exception as exc:  # never let an exception carry the key upward
            return _fail("crash", f"{self.label}: {type(exc).__name__}: {exc}", key)

    def _post(self, base: str, key: str | None, model: str, req: TurnRequest) -> TurnResult:
        data = json.dumps(self._body(model, req.prompt, req.effort)).encode()
        headers = {"Content-Type": "application/json", "Accept": "application/json",
                   "User-Agent": f"{identity.COMMAND}/{__version__}"}
        if key:
            headers["Authorization"] = f"Bearer {key}"
        request = urllib.request.Request(f"{base}/chat/completions", data=data, method="POST",
                                         headers=headers)
        local = self.name == "local"
        # One attempt only. A 429 is reported, never retried here (agents decide).
        try:
            with (_DIRECT if local else _OPENER).open(request, timeout=req.timeout_s) as resp:
                raw = resp.read()
        except urllib.error.HTTPError as exc:
            with exc:
                return self._http_failure(exc, key)
        except (TimeoutError, socket.timeout):
            return _fail("timeout", f"{self.label} gave no answer within {req.timeout_s}s", key)
        except urllib.error.URLError as exc:
            if isinstance(exc.reason, (TimeoutError, socket.timeout)):
                return _fail("timeout", f"{self.label} gave no answer within {req.timeout_s}s",
                             key)
            where = f"{self.label} at {urlparse(base).hostname}" if local else self.label
            return _fail("crash", f"could not reach {where}: {exc.reason}", key)
        try:
            obj = json.loads(raw)
            if isinstance(obj, dict) and obj.get("error"):
                message = _error_text(obj)
                return _fail(classify(message).kind, f"{self.label}: {message}", key)
            choice = obj["choices"][0]
            text = choice["message"].get("content") or ""
            if local:
                text = _mark_unfinished(str(text), choice.get("finish_reason"))
        except (ValueError, KeyError, IndexError, TypeError, AttributeError):
            return _fail("crash", f"{self.label} returned an unreadable response", key)
        # Usage is the gateway's own object, stored unchanged (shapes differ by
        # gateway). Metered-ness is a provider feature, not a usage field.
        usage = obj.get("usage") if isinstance(obj.get("usage"), dict) else None
        model_seen = obj.get("model") if isinstance(obj.get("model"), str) else None
        return TurnResult(True, str(text), usage, model_seen, None)

    def _http_failure(self, exc: urllib.error.HTTPError, key: str) -> TurnResult:
        try:
            body = exc.read().decode("utf-8", "replace")
        except Exception:
            body = ""
        try:
            message = _error_text(json.loads(body))
        except ValueError:
            message = body
        code = exc.code
        if 300 <= code < 400:
            host = urlparse(exc.headers.get("Location") or "").hostname if exc.headers else None
            return _fail("unsupported", f"{self.label} answered HTTP {code} redirecting to "
                         f"{host or 'an unnamed location'}; not followed, so the key went "
                         "nowhere else. Check base_url.", key)
        detail = f"{self.label} HTTP {code}: {message}".strip()
        # 402 is OpenRouter's "out of credits": the lane's allowance, so quota.
        if code in (429, 402):
            return _fail("quota", detail, key, _reset_from(exc.headers, message))
        if code in (401, 403):
            return _fail("auth", detail, key)
        if code in (400, 404):
            return _fail("unsupported", detail, key)
        return _fail("crash", detail, key)


def _mark_unfinished(text: str, finish_reason) -> str:
    """Pass on what the server reported about an answer it did not finish."""
    if not text.strip():
        return f"[choir: the server returned no answer text, finish_reason={finish_reason}]"
    if finish_reason == "length":
        return ("[choir: incomplete, the server stopped at its token limit, "
                "finish_reason=length]\n\n" + text)
    return text


def _key(env_name: str | None, env: dict | None = None) -> str | None:
    if not env_name:
        return None
    return (env or {}).get(env_name) or os.environ.get(env_name)


def _error_text(obj) -> str:
    if isinstance(obj, dict):
        err = obj.get("error", obj)
        if isinstance(err, dict):
            return str(err.get("message") or err.get("code") or "")
        return str(err)
    return str(obj)


def _reset_from(headers, message: str) -> str | None:
    headers = headers or {}
    retry = headers.get("Retry-After")
    if retry:
        if retry.strip().isdigit():
            return parse_reset(f"retry after {retry.strip()} seconds")
        try:
            return iso(parsedate_to_datetime(retry))
        except (TypeError, ValueError):
            pass
    for name in ("X-RateLimit-Reset", "X-RateLimit-Reset-Requests",
                 "X-RateLimit-Reset-Tokens"):
        val = (headers.get(name) or "").strip()
        secs = _duration(val)
        if secs is not None:
            return iso(datetime.now(timezone.utc) + timedelta(seconds=secs))
        if val and val.isdigit():
            n = int(val)
            if n > 1e12:
                n //= 1000
            if n > 1e9:
                return iso(datetime.fromtimestamp(n, timezone.utc))
            return parse_reset(f"retry after {n} seconds")
    return parse_reset(message)


_DURATION = re.compile(r"(\d+(?:\.\d+)?)(ms|h|m|s)")


def _duration(val: str) -> float | None:
    """OpenAI-style reset durations such as '30s', '1m30s', '250ms', '1h2m'."""
    if not val or val.isdigit() or not re.fullmatch(r"(?:\d+(?:\.\d+)?(?:ms|h|m|s))+", val):
        return None
    scale = {"ms": 0.001, "s": 1, "m": 60, "h": 3600}
    return sum(float(n) * scale[u] for n, u in _DURATION.findall(val))


def _fail(kind: str, detail: str, key: str | None, reset_at: str | None = None) -> TurnResult:
    if key:
        detail = detail.replace(key, "[redacted]")
    return TurnResult(False, "", None, None, Failure(kind, redact(detail), reset_at))

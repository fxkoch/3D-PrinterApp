"""GitHub for cloud slicing (API.md 16.2/16.4), like CloudSliceClient in CloudSlicer.swift: verify, jobs branch, blobs
(streamed base64, never the whole file in memory), tree + commit + ref update with retries, dispatch, run lookup, raw
results streamed to disk, artifact as the fallback. Plus the stored configuration (cloud.json) and the token's expiry
date from the `github-authentication-token-expiration` header. The token is never logged or returned."""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import math
import re
import time
import zipfile
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

from ..errors import ApiError, invalid
from ..eventlog import EventLog
from ..outbound import Outbound, OutboundError, Reply, TooLarge
from ..store import write_atomic
from ..vault import Vault

log = logging.getLogger("makerslice.github")

JOBS_BRANCH = "slice-jobs"
WORKFLOW = "cloud-slice.yml"
TOKEN_NAME = "github-token"
REPO_RE = re.compile(r"^[A-Za-z0-9-]{1,39}/[A-Za-z0-9._-]{1,100}$")
BRANCH_RE = re.compile(r"^[A-Za-z0-9._/-]{1,100}$")
TOKEN_RE = re.compile(r"^[A-Za-z0-9_]{1,255}$")
RAW_LIMIT = 100 * 1024 * 1024
B64_BLOCK = 48 * 1024  # a multiple of 3: the base64 pieces join without padding
WARN_DAYS, LOG_DAYS = 14, 7
DENIED = "GitHub verweigert den Zugriff. Token prüfen: Rechte „Contents“ und „Actions“ (Lesen & Schreiben) für das Repository."
WORKFLOW_MISSING = "Im Repository fehlt der Workflow „cloud-slice.yml“ (auf dem gewählten Branch)."
NOT_CONFIGURED = "Cloud-Slicing ist nicht eingerichtet (Einstellungen → Profi-Slicing)."


def denied() -> ApiError:
    return ApiError(502, "cloud_denied", DENIED)


def workflow_missing() -> ApiError:
    return ApiError(409, "workflow_missing", WORKFLOW_MISSING)


def cloud_failed(message: str) -> ApiError:
    return ApiError(502, "cloud_failed", message)


def parse_expiry(value: str | None) -> float | None:
    """"2026-12-31 00:00:00 UTC" or with ±hhmm."""
    if not value:
        return None
    v = value.strip()
    for f in ("%Y-%m-%d %H:%M:%S %z", "%Y-%m-%d %H:%M:%S %Z", "%Y-%m-%d %H:%M:%S"):
        try:
            dt = datetime.strptime(v, f)
        except ValueError:
            continue
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    return None


def short_date(ts: float) -> str:
    return datetime.fromtimestamp(ts).strftime("%d.%m.%y")


# --- stored configuration ----------------------------------------------------------------------------------------------

class CloudSettings:
    def __init__(self, state_dir: Path, vault: Vault, default_repo: str, eventlog: EventLog) -> None:
        self.path = state_dir / "cloud.json"
        self.vault = vault
        self.eventlog = eventlog
        self.data = {"repository": default_repo, "branch": "", "tokenExpiry": None, "repoPrivate": None,
                     "workflowBranch": None, "check": None, "warnedDay": None}
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                self.data.update({k: v for k, v in raw.items() if k in self.data})
        except (OSError, ValueError):
            pass

    def save(self) -> None:
        write_atomic(self.path, json.dumps(self.data, ensure_ascii=False).encode())

    def token(self) -> str | None:
        t = self.vault.read_text(TOKEN_NAME)
        return t or None

    @property
    def repository(self) -> str:
        return self.data["repository"] or ""

    @property
    def configured(self) -> bool:
        return bool(REPO_RE.match(self.repository)) and self.token() is not None

    def update(self, body: dict) -> None:
        repo = body.get("repository", self.repository)
        if not isinstance(repo, str) or not REPO_RE.match(repo.strip()):
            raise invalid("Bitte das Repository als „Besitzer/Name“ eintragen.", "repository")
        branch = body.get("branch", self.data["branch"])
        if branch is None:
            branch = ""
        if not isinstance(branch, str) or (branch.strip() and (not BRANCH_RE.match(branch.strip()) or ".." in branch)):
            raise invalid("Ungültiger Branch-Name.", "branch")
        token_changed = False
        if "token" in body:
            token = body["token"]
            if token is None:
                self.vault.delete(TOKEN_NAME)
                token_changed = True
            elif isinstance(token, str) and token.strip():
                if not TOKEN_RE.match(token.strip()):
                    raise invalid("Der Token besteht nur aus Buchstaben, Ziffern und „_“ (höchstens 255 Zeichen).", "token")
                self.vault.write(TOKEN_NAME, token.strip().encode())
                token_changed = True
            elif not (isinstance(token, str) and not token.strip()):
                raise invalid("Ungültiger Token.", "token")
        repo_changed = repo.strip() != self.repository or branch.strip() != self.data["branch"]
        self.data["repository"], self.data["branch"] = repo.strip(), branch.strip()
        if token_changed:
            self.data.update(tokenExpiry=None, warnedDay=None)
        if token_changed or repo_changed:
            self.data.update(check=None, repoPrivate=None if repo_changed else self.data["repoPrivate"],
                             workflowBranch=None)
        self.save()

    def note_expiry(self, header: str | None) -> None:
        """From a successful GitHub reply: the token's expiry (or "none" when GitHub sends no header)."""
        value = parse_expiry(header)
        new = value if value is not None else "none"
        if self.data["tokenExpiry"] != new:
            self.data["tokenExpiry"] = new
            self.save()

    def expiry_info(self, now: float | None = None) -> tuple[float | None, int | None, str | None]:
        now = now or time.time()
        exp = self.data["tokenExpiry"]
        if self.token() is None or exp is None:
            return None, None, None
        if exp == "none":
            return None, None, "Dieser Token läuft nie ab. Empfohlen ist ein Token mit Ablaufdatum (z. B. 90 Tage)."
        days = math.floor((exp - now) / 86400)
        if exp <= now:
            return exp, 0, f"Der GitHub-Token ist am {short_date(exp)} abgelaufen. Bitte einen neuen eintragen."
        if days <= WARN_DAYS:
            return exp, days, (f"Der GitHub-Token läuft am {short_date(exp)} ab (noch {days} Tage). "
                               "Bitte rechtzeitig einen neuen eintragen.")
        return exp, days, None

    def daily_warning(self) -> None:
        """≤ 7 days left (or expired): one log entry per day (warning, „Cloud“)."""
        exp, days, warning = self.expiry_info()
        today = time.strftime("%Y-%m-%d")
        if exp is None or days is None or days > LOG_DAYS or not warning or self.data["warnedDay"] == today:
            return
        self.data["warnedDay"] = today
        self.save()
        self.eventlog.add("warning", warning, "Cloud")

    def config_json(self) -> dict:
        exp, days, warning = self.expiry_info()
        return {"repository": self.repository, "branch": self.data["branch"], "tokenSet": self.token() is not None,
                "configured": self.configured, "tokenExpiresAt": int(exp) if exp else None, "tokenDaysLeft": days,
                "tokenWarning": warning, "repoPrivate": self.data["repoPrivate"],
                "workflowBranch": self.data["workflowBranch"], "check": self.data["check"]}

    def record_check(self, ok: bool, message: str, private=None, branch: str | None = None) -> None:
        self.data["check"] = {"ok": ok, "at": round(time.time(), 3), "message": message}
        if private is not None:
            self.data["repoPrivate"] = bool(private)
        if branch:
            self.data["workflowBranch"] = branch
        self.save()


# --- API client ------------------------------------------------------------------------------------------------------------

class GitHub:
    def __init__(self, ob: Outbound, settings: CloudSettings) -> None:
        token = settings.token()
        if token is None or not REPO_RE.match(settings.repository):
            raise ApiError(409, "not_configured", NOT_CONFIGURED)
        self.ob = ob
        self.settings = settings
        self.repo = settings.repository
        self._token = token
        self.base = ob.base("github")

    def _headers(self, accept: str = "application/vnd.github+json") -> dict:
        return {"Authorization": f"Bearer {self._token}", "Accept": accept, "X-GitHub-Api-Version": "2022-11-28"}

    def _url(self, path: str) -> str:
        return f"{self.base}/{path}"

    def _check(self, reply: Reply, path: str) -> Reply:
        if reply.status < 400:
            self.settings.note_expiry(reply.headers.get("github-authentication-token-expiration"))
            return reply
        message = None
        o = reply.json()
        if isinstance(o, dict) and isinstance(o.get("message"), str):
            message = o["message"][:300]
        log.info("GitHub %s → HTTP %d", path.split("?", 1)[0], reply.status)
        if reply.status in (401, 403):
            raise denied()
        if reply.status == 404:
            raise cloud_failed(f"Nicht gefunden auf GitHub: {path.split('?', 1)[0]}")
        e = cloud_failed(f"GitHub-Fehler {reply.status}: {message or path.split('?', 1)[0]}")
        e.details = {"status": reply.status}
        raise e

    async def call(self, method: str, path: str, body=None, *, accept: str = "application/vnd.github+json",
                   data=None, headers: dict | None = None, timeout: float = 30.0) -> Reply:
        try:
            reply = await self.ob.request(method, self._url(path), json_body=body, data=data, timeout=timeout,
                                          headers={**self._headers(accept), **(headers or {})})
        except OutboundError as e:
            raise cloud_failed(f"GitHub ist nicht erreichbar: {e}") from None
        return self._check(reply, path)

    async def json(self, method: str, path: str, body=None) -> dict:
        o = (await self.call(method, path, body)).json()
        return o if isinstance(o, dict) else {}

    # --- 1 verify ---------------------------------------------------------------------------------------------------
    async def verify(self) -> tuple[str, dict]:
        """(workflow branch, repository info); raises workflow_missing when cloud-slice.yml is not on that branch."""
        info = await self.json("GET", f"repos/{self.repo}")
        branch = self.settings.data["branch"] or (info.get("default_branch") if isinstance(info.get("default_branch"), str)
                                                  else "main")
        try:
            await self.call("GET", f"repos/{self.repo}/contents/.github/workflows/{WORKFLOW}?ref={quote(branch, safe='')}")
        except ApiError as e:
            if e.code == "cloud_failed" and e.message.startswith("Nicht gefunden"):
                raise workflow_missing() from None
            raise
        return branch, info

    # --- 2 jobs branch ----------------------------------------------------------------------------------------------
    async def ensure_jobs_branch(self, base: str) -> None:
        try:
            await self.call("GET", f"repos/{self.repo}/git/ref/heads/{JOBS_BRANCH}")
            return
        except ApiError as e:
            if not e.message.startswith("Nicht gefunden"):
                raise
        ref = await self.json("GET", f"repos/{self.repo}/git/ref/heads/{base}")
        sha = (ref.get("object") or {}).get("sha") if isinstance(ref.get("object"), dict) else None
        if not isinstance(sha, str):
            raise cloud_failed(f"Branch {base} nicht lesbar.")
        await self.call("POST", f"repos/{self.repo}/git/refs", {"ref": f"refs/heads/{JOBS_BRANCH}", "sha": sha})

    # --- 3 blobs ----------------------------------------------------------------------------------------------------
    async def blob_bytes(self, data: bytes) -> str:
        o = await self.json("POST", f"repos/{self.repo}/git/blobs",
                            {"content": base64.b64encode(data).decode(), "encoding": "base64"})
        if not isinstance(o.get("sha"), str):
            raise cloud_failed("Upload fehlgeschlagen.")
        return o["sha"]

    async def blob_file(self, path: Path, progress: Callable[[int, int], None] | None = None) -> str:
        """The JSON body {"encoding": "base64", "content": "…"} streamed: base64 in pieces of 48 KB raw data."""
        size = path.stat().st_size
        head, tail = b'{"encoding":"base64","content":"', b'"}'
        length = len(head) + 4 * ((size + 2) // 3) + len(tail)

        async def body():
            yield head
            sent = 0
            with open(path, "rb") as f:
                while chunk := await asyncio.to_thread(f.read, B64_BLOCK):
                    sent += len(chunk)
                    yield base64.b64encode(chunk)
                    if progress:
                        progress(sent, size)
            yield tail
        reply = await self.call("POST", f"repos/{self.repo}/git/blobs", data=body(), timeout=900,
                                headers={"Content-Type": "application/json", "Content-Length": str(length)})
        o = reply.json()
        if not isinstance(o, dict) or not isinstance(o.get("sha"), str):
            raise cloud_failed("Upload fehlgeschlagen.")
        return o["sha"]

    # --- 4 commit ---------------------------------------------------------------------------------------------------
    async def commit(self, files: list[tuple[str, str]], message: str) -> None:
        for attempt in range(4):
            ref = await self.json("GET", f"repos/{self.repo}/git/ref/heads/{JOBS_BRANCH}")
            head = (ref.get("object") or {}).get("sha") if isinstance(ref.get("object"), dict) else None
            if not isinstance(head, str):
                raise cloud_failed("Branch nicht lesbar.")
            parent = await self.json("GET", f"repos/{self.repo}/git/commits/{head}")
            base_tree = (parent.get("tree") or {}).get("sha") if isinstance(parent.get("tree"), dict) else None
            if not isinstance(base_tree, str):
                raise cloud_failed("Commit nicht lesbar.")
            tree = await self.json("POST", f"repos/{self.repo}/git/trees", {
                "base_tree": base_tree,
                "tree": [{"path": p, "mode": "100644", "type": "blob", "sha": sha} for p, sha in files]})
            if not isinstance(tree.get("sha"), str):
                raise cloud_failed("Tree fehlgeschlagen.")
            commit = await self.json("POST", f"repos/{self.repo}/git/commits",
                                     {"message": message, "tree": tree["sha"], "parents": [head]})
            if not isinstance(commit.get("sha"), str):
                raise cloud_failed("Commit fehlgeschlagen.")
            try:
                await self.call("PATCH", f"repos/{self.repo}/git/refs/heads/{JOBS_BRANCH}",
                                {"sha": commit["sha"], "force": False})
                return
            except ApiError as e:
                if attempt < 3 and (e.details or {}).get("status") == 422:
                    continue  # someone else pushed: rebuild on the new head
                raise

    # --- 5 dispatch, 6 runs ---------------------------------------------------------------------------------------------
    async def dispatch(self, job_id: str, branch: str) -> None:
        try:
            await self.call("POST", f"repos/{self.repo}/actions/workflows/{WORKFLOW}/dispatches",
                            {"ref": branch, "inputs": {"job_id": job_id}})
        except ApiError as e:
            if e.message.startswith("Nicht gefunden"):
                raise workflow_missing() from None
            raise

    async def find_run(self, job_id: str) -> dict | None:
        o = await self.json("GET", f"repos/{self.repo}/actions/workflows/{WORKFLOW}/runs?event=workflow_dispatch&per_page=30")
        for run in o.get("workflow_runs") or []:
            if isinstance(run, dict):
                title = run.get("display_title") if isinstance(run.get("display_title"), str) else run.get("name")
                if isinstance(title, str) and job_id in title:
                    return run
        return None

    # --- 7 results ----------------------------------------------------------------------------------------------------
    def _contents(self, job_id: str, name: str) -> str:
        return f"repos/{self.repo}/contents/jobs/{job_id}/{name}?ref={JOBS_BRANCH}"

    async def result_json(self, job_id: str) -> dict | None:
        try:
            reply = await self.call("GET", self._contents(job_id, "result.json"), accept="application/vnd.github.raw")
        except ApiError as e:
            if e.code == "cloud_failed" and e.message.startswith("Nicht gefunden"):
                return None
            raise
        o = reply.json()
        return o if isinstance(o, dict) else None

    async def raw_to_file(self, job_id: str, name: str, target: Path) -> bool:
        """Streams jobs/<id>/<name> from the jobs branch; False when GitHub cannot hand it out (404, too large)."""
        path = self._contents(job_id, name)
        # Large G-codes (20–40 MB, multi-colour plates) sometimes break off mid-download ("Antwort unvollständig",
        # 2026-12-12): three tries, then False – the caller fetches the zipped run artifact instead.
        for attempt in range(3):
            try:
                status, _, headers = await self.ob.download_to(self._url(path), target, limit=RAW_LIMIT, kind="api",
                                                               headers=self._headers("application/vnd.github.raw"),
                                                               accept_status=(200,))
                break
            except TooLarge:
                return False
            except OutboundError as e:
                log.info("G-Code-Download Versuch %d fehlgeschlagen: %s", attempt + 1, e)
                if attempt == 2:
                    return False
                await asyncio.sleep(3 * (attempt + 1))
        if status == 200:
            self.settings.note_expiry(headers.get("github-authentication-token-expiration"))
            return True
        if status in (401, 403):
            raise denied()
        if status in (404, 403, 413, 422):
            return False
        raise cloud_failed(f"GitHub-Fehler {status}: {path.split('?', 1)[0]}")

    async def artifact(self, run_id: int, job_id: str, workdir: Path) -> tuple[dict | None, Path | None]:
        """7b: artifact result-<id> → ZIP on disk → result.json / result.gcode streamed out of it."""
        o = await self.json("GET", f"repos/{self.repo}/actions/runs/{int(run_id)}/artifacts")
        art = next((a for a in o.get("artifacts") or [] if isinstance(a, dict) and a.get("name") == f"result-{job_id}"), None)
        if art is None or not isinstance(art.get("archive_download_url"), str):
            return None, None
        url = art["archive_download_url"]
        if not url.startswith(self.base + "/"):
            return None, None
        zpath = workdir / "artifact.zip"
        try:
            status, _, _ = await self.ob.download_to(url, zpath, limit=RAW_LIMIT * 2, kind="api", headers=self._headers())
        except OutboundError as e:
            raise cloud_failed(f"GitHub ist nicht erreichbar: {e}") from None
        if status != 200:
            return None, None

        def extract() -> tuple[dict | None, Path | None]:
            info, gcode = None, None
            with zipfile.ZipFile(zpath) as z:
                for zi in z.infolist():
                    base = zi.filename.rsplit("/", 1)[-1]
                    if base == "result.json" and zi.file_size < 1024 * 1024:
                        try:
                            info = json.loads(z.read(zi))
                        except ValueError:
                            info = None
                    elif base == "result.gcode" and zi.file_size <= RAW_LIMIT * 4:
                        gcode = workdir / "result.gcode"
                        with z.open(zi) as src, open(gcode, "wb") as dst:
                            while chunk := src.read(1024 * 1024):
                                dst.write(chunk)
            zpath.unlink(missing_ok=True)
            return (info if isinstance(info, dict) else None), gcode
        return await asyncio.to_thread(extract)

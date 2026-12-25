#!/usr/bin/env python3
"""Server-side status monitor. Runs from GitHub Actions, not from visitors' browsers."""
import json
import os
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
OUTPUT = Path(os.environ.get("STATUS_OUTPUT", ROOT / "status-live.json"))
PREVIOUS = OUTPUT
TIMEOUT = 45
USER_AGENT = "AnthonyStatusMonitor/1.0 (+https://github.com/anthonydev-1/anthony)"

SERVICES = [
    {"id": "website", "name": "Anthony website", "description": "Hosted on Render", "url": "https://anthony-yojq.onrender.com/"},
    {"id": "tally", "name": "Tally Calculator", "description": "Hosted on GitHub Pages", "url": "https://anthonydev-1.github.io/Tallycalculator/"},
    {"id": "tabpad", "name": "Tabpad", "description": "Hosted on GitHub Pages", "url": "https://anthonydev-1.github.io/Notepad/"},
    {"id": "github", "name": "GitHub", "description": "GitHub hosting and platform status", "url": "https://www.githubstatus.com/api/v2/status.json", "status_api": True},
    {"id": "render", "name": "Render", "description": "Render hosting platform status", "url": "https://status.render.com/api/v2/status.json", "status_api": True},
    {"id": "yapin", "name": "Yapin", "description": "Yapin platform", "url": "https://www.yapin.gg/"},
]

def request(url):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json,text/html,*/*"})
    started = time.monotonic()
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as response:
            body = response.read(1_500_000)
            return response.status, body, round((time.monotonic() - started) * 1000)
    except urllib.error.HTTPError as exc:
        return exc.code, b"", round((time.monotonic() - started) * 1000)
    except Exception as exc:
        return 0, str(exc).encode("utf-8", "replace"), None

def read_json(url):
    code, body, elapsed = request(url)
    if code < 200 or code >= 400:
        raise RuntimeError("HTTP " + str(code or "connection error"))
    try:
        return json.loads(body.decode("utf-8")), elapsed
    except Exception as exc:
        raise RuntimeError("Invalid status response") from exc

def check_service(service, previous):
    code, body, elapsed = request(service["url"])
    detail = ""
    state = "operational"
    if code == 0 or code >= 500:
        state, detail = "outage", "Could not reach the service" if code == 0 else "HTTP " + str(code)
    elif code >= 400:
        state, detail = "degraded", "Service responded with HTTP " + str(code)
    elif service.get("status_api"):
        try:
            payload = json.loads(body.decode("utf-8"))
            indicator = (payload.get("status") or {}).get("indicator", "unknown")
            description = (payload.get("status") or {}).get("description", "")
            if indicator not in ("none", "operational"):
                state = "degraded"
                detail = description or "The provider reports an active service issue"
        except Exception:
            state, detail = "degraded", "The provider status response could not be read"

    history = list(previous.get("history", []))
    history.append(1 if state == "operational" else 2 if state == "degraded" else 0)
    history = history[-30:]
    failures = int(previous.get("failure_count", 0)) + 1 if state == "outage" else 0
    successes = int(previous.get("success_count", 0)) + 1 if state == "operational" else 0
    return {
        "id": service["id"], "name": service["name"], "description": service["description"],
        "status": state, "response_ms": elapsed, "checked_at": datetime.now(timezone.utc).isoformat(),
        "detail": detail, "history": history, "failure_count": failures, "success_count": successes,
    }

def provider_incidents(source, url):
    try:
        payload, _ = read_json(url)
        result = []
        for incident in payload.get("incidents", [])[:20]:
            updates = incident.get("incident_updates") or []
            latest = updates[0] if updates else {}
            raw_status = incident.get("status") or latest.get("status") or "investigating"
            result.append({
                "id": source.lower() + "-" + str(incident.get("id", "")),
                "date": incident.get("created_at") or latest.get("created_at") or "",
                "title": incident.get("name") or "Provider incident",
                "status": raw_status.replace("_", " ").title(),
                "body": latest.get("body") or "",
                "source": source,
                "url": incident.get("shortlink") or url.split("/api/")[0] + "/incidents/" + str(incident.get("id", "")),
            })
        return result
    except Exception:
        return []

def main():
    try:
        previous_data = json.loads(PREVIOUS.read_text(encoding="utf-8"))
    except Exception:
        previous_data = {}
    previous_services = {item.get("id"): item for item in previous_data.get("services", [])}
    now = datetime.now(timezone.utc).isoformat()
    services = [check_service(item, previous_services.get(item["id"], {})) for item in SERVICES]
    services.append({
        "id": "tasktrack", "name": "TaskTrack",
        "description": "Source code hosted on GitHub · no live deployment URL configured",
        "status": "not_monitored", "response_ms": None, "checked_at": now,
        "detail": "Repository is available on GitHub, but no live app URL is configured",
        "history": [], "failure_count": 0, "success_count": 0,
    })

    incidents = [item for item in previous_data.get("incidents", []) if item.get("source") == "Monitor"]
    for service in services:
        old = next((x for x in incidents if x.get("service_id") == service["id"] and x.get("status") != "Resolved"), None)
        if service["failure_count"] >= 2 and old is None:
            incidents.append({
                "id": "monitor-" + service["id"] + "-" + now[:10],
                "service_id": service["id"], "date": now, "title": service["name"] + " is unavailable",
                "status": "Investigating", "body": "The monitor has detected repeated failed checks.",
                "source": "Monitor", "url": "",
            })
        elif old and service["success_count"] >= 2:
            old["status"] = "Resolved"
            old["body"] = "The service has passed consecutive checks again."
            old["resolved_at"] = now

    try:
        local = json.loads((ROOT / "status.json").read_text(encoding="utf-8"))
        for i, item in enumerate(local.get("incidents", [])):
            incidents.append({
                "id": item.get("id", "local-" + str(i)), "date": item.get("date", ""),
                "title": item.get("title", "Incident"), "status": item.get("status", "Resolved"),
                "body": item.get("body", ""), "source": item.get("source", "Local update"),
                "url": item.get("url", ""),
            })
    except Exception:
        pass

    counts = [x["status"] for x in services]
    overall = "outage" if "outage" in counts else "degraded" if "degraded" in counts else "operational"
    output = {
        "updated_at": now, "overall": overall, "services": services,
        "incidents": incidents[-60:],
    }
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(json.dumps(output, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("Wrote status snapshot:", overall, "at", now)

if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""Run a deterministic 90-second Gerah judge walkthrough."""

from __future__ import annotations

import os
import queue
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from uuid import uuid4

from playwright.sync_api import sync_playwright


ROOT = Path(__file__).resolve().parents[2]
OUTPUT = Path(__file__).resolve().parent
BASE_URL = "http://127.0.0.1:8765"
WEBM = OUTPUT / "gerah-hris-v3-judge-90s-source.webm"
MP4 = OUTPUT / "gerah-hris-v3-judge-90s.mp4"
OVERRIDE_REASON = "Interview demo: HR leadership approved a documented exception."


def assert_port_free() -> None:
    with socket.socket() as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(("127.0.0.1", 8765))
        except OSError as exc:
            raise RuntimeError("Port 8765 is already in use; stop that server before this demo.") from exc


def wait_for_credentials(process: subprocess.Popen[str]) -> str:
    lines: queue.Queue[str] = queue.Queue()
    captured: list[str] = []

    def read_output() -> None:
        assert process.stdout is not None
        for line in process.stdout:
            captured.append(line.rstrip())
            lines.put(line.rstrip())

    threading.Thread(target=read_output, daemon=True).start()
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError("Gerah exited during startup:\n" + "\n".join(captured))
        try:
            line = lines.get(timeout=0.25)
        except queue.Empty:
            continue
        match = re.match(r"\s*pat:\s*(\S+)", line)
        if match:
            return match.group(1)
    raise TimeoutError("Timed out waiting for the isolated demo login.")


def wait_for_server(process: subprocess.Popen[str]) -> None:
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError("Gerah exited before accepting requests.")
        try:
            urllib.request.urlopen(BASE_URL + "/api/me", timeout=1)
        except urllib.error.HTTPError as exc:
            if exc.code == 401:
                return
        except (OSError, TimeoutError):
            pass
        time.sleep(0.2)
    raise TimeoutError("Gerah did not become ready on 127.0.0.1:8765.")


def stop_server(process: subprocess.Popen[str]) -> None:
    if process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


def create_review(db_path: Path) -> None:
    sys.path.insert(0, str(ROOT))
    import mutations

    with sqlite3.connect(db_path) as db:
        mutations.record_jd_review(
            db,
            {
                "jd_id": "jd-demo-senior-analyst",
                "job_id": "job-demo-senior-analyst",
                "role": "Senior Data Analyst",
                "jd_version": 1,
                "job_level": "L5",
                "status": "ACTIVE",
                "source_event": "jd_review",
                "last_reviewed_at": "2026-12-01",
                "reviewed_by": "demo-reviewer",
            },
            tenant_id="demo-co",
            actor_id="demo-reviewer",
        )


def mutation_payload(operation_id: str) -> dict:
    return {
        "operation_id": operation_id,
        "op": "hire_employee",
        "effective_from": "2027-01-15",
        "payload": {
            "person_id": "person-demo-level-fit",
            "legal_name": "Avery Example",
            "reason_code": "new_hire",
            "jd_id": "jd-demo-senior-analyst",
            "job_id": "job-demo-senior-analyst",
            "role": "Senior Data Analyst",
            "jd_version": 1,
            "job_level": "L5",
            "hire_level": "L1",
            "rate": "42.00",
            "pay_type": "hourly",
        },
    }


def set_judge_overlays(page, caption: str, phase: str) -> None:
    page.evaluate(
        """args => {
            const {caption, phase} = args;
            let strip = document.getElementById("gerah-architecture-strip");
            if (!strip) {
                strip = document.createElement("div");
                strip.id = "gerah-architecture-strip";
                Object.assign(strip.style, {
                    position: "fixed", left: "0", right: "0", top: "0", zIndex: "2147483647",
                    minHeight: "54px", display: "none", alignItems: "center", justifyContent: "center",
                    boxSizing: "border-box", padding: "10px 24px", background: "#0f172a",
                    color: "#ffffff", fontFamily: "system-ui, -apple-system, Segoe UI, sans-serif",
                    fontSize: "16px", fontWeight: "700", textAlign: "center"
                });
                document.body.appendChild(strip);
            }
            let panel = document.getElementById("gerah-judge-panel");
            if (!panel) {
                panel = document.createElement("div");
                panel.id = "gerah-judge-panel";
                Object.assign(panel.style, {
                    position: "fixed", left: "24px", right: "24px", bottom: "112px",
                    zIndex: "2147483646", display: "none", boxSizing: "border-box",
                    padding: "18px 22px", background: "rgba(15, 23, 42, 0.96)",
                    color: "#ffffff", borderRadius: "12px",
                    fontFamily: "system-ui, -apple-system, Segoe UI, sans-serif",
                    fontSize: "18px", lineHeight: "1.45", textAlign: "left",
                    boxShadow: "0 10px 30px rgba(15,23,42,.28)"
                });
                document.body.appendChild(panel);
            }
            let captionBar = document.getElementById("gerah-demo-caption");
            if (!captionBar) {
                captionBar = document.createElement("div");
                captionBar.id = "gerah-demo-caption";
                Object.assign(captionBar.style, {
                    position: "fixed", left: "0", right: "0", bottom: "0",
                    zIndex: "2147483647", minHeight: "92px", display: "flex",
                    alignItems: "center", justifyContent: "center", boxSizing: "border-box",
                    padding: "18px 32px", background: "#1e293b", color: "#ffffff",
                    fontFamily: "system-ui, -apple-system, Segoe UI, sans-serif",
                    fontSize: "clamp(18px, 1.55vw, 28px)", fontWeight: "700",
                    lineHeight: "1.25", textAlign: "center",
                    boxShadow: "0 -4px 18px rgba(15, 23, 42, 0.28)"
                });
                document.body.appendChild(captionBar);
            }
            strip.style.display = phase === "architecture" ? "flex" : "none";
            panel.style.display = phase === "notes" ? "block" : "none";
            captionBar.textContent = caption;
        }""",
        {"caption": caption, "phase": phase},
    )


def set_notes(page, html: str) -> None:
    set_judge_overlays(page, "Judge evidence · local prototype / synthetic-data walkthrough", "notes")
    page.evaluate(
        """html => {
            document.getElementById("gerah-judge-panel").innerHTML = html;
        }""",
        html,
    )


def run_tests() -> tuple[int, int]:
    result = subprocess.run(
        [sys.executable, "-m", "unittest", "discover", "-s", "tests", "-p", "test_*.py"],
        cwd=ROOT,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    match = re.search(r"Ran (\d+) tests", result.stdout)
    total = int(match.group(1)) if match else 0
    failures = result.stdout.count("\nFAIL:")
    errors = result.stdout.count("\nERROR:")
    if result.returncode == 0:
        failures = 0
        errors = 0
    return total, failures + errors


def main() -> None:
    assert_port_free()
    OUTPUT.mkdir(parents=True, exist_ok=True)
    operation_id = f"demo-judge-{uuid4().hex[:10]}"
    empty_reason_operation = f"{operation_id}-empty-reason"
    override_operation = f"{operation_id}-override"

    with tempfile.TemporaryDirectory(prefix="gerah-judge-demo-") as temp_dir:
        db_path = Path(temp_dir) / "demo.sqlite3"
        env = os.environ.copy()
        env["MONEII_DB"] = str(db_path)
        env["PYTHONUNBUFFERED"] = "1"
        process = subprocess.Popen(
            [sys.executable, "app.py"],
            cwd=ROOT,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
        )
        try:
            password = wait_for_credentials(process)
            wait_for_server(process)
            create_review(db_path)

            with sync_playwright() as playwright:
                browser = playwright.chromium.launch()
                context = browser.new_context(
                    viewport={"width": 1440, "height": 1100},
                    record_video_dir=str(OUTPUT),
                    record_video_size={"width": 1440, "height": 1100},
                )
                page = context.new_page()
                page.set_default_timeout(12000)
                try:
                    page.goto(BASE_URL, wait_until="networkidle")
                    page.locator("#lu").fill("pat")
                    page.locator("#lp").fill(password)
                    page.locator("#loginform button").click()
                    page.locator("#app").wait_for(state="visible")
                    page.locator('[data-tab="integrity"]').click()
                    page.locator(".control-finding").first.wait_for()

                    set_judge_overlays(
                        page,
                        "Architecture: HRIS UI → mutation API → policy gate → tenant audit",
                        "architecture",
                    )
                    page.evaluate(
                        """() => {
                            document.getElementById("gerah-architecture-strip").innerHTML =
                                "<strong>Gerah prototype / synthetic data</strong>" +
                                "&nbsp;&nbsp;•&nbsp;&nbsp;Browser → /api/mutations → JD gate → SQLite audit";
                        }"""
                    )
                    page.wait_for_timeout(15000)

                    blocked_finding = page.get_by_role(
                        "button", name=re.compile("Junior-level hire linked to a senior JD")
                    )
                    blocked_finding.click()
                    page.get_by_role("heading", name="Why was this blocked?").wait_for()
                    set_judge_overlays(
                        page,
                        "BLOCKED (400): JD_LEVEL_MISMATCH — Junior hire stopped before commit",
                        "normal",
                    )

                    blocked_response = context.request.post(
                        BASE_URL + "/api/mutations",
                        data=mutation_payload(operation_id),
                    )
                    blocked_body = blocked_response.json()
                    if blocked_response.status != 400 or "JD_LEVEL_MISMATCH" not in blocked_body.get("error", ""):
                        raise AssertionError(f"Expected JD mismatch rejection: {blocked_body}")

                    page.wait_for_timeout(5000)

                    empty_override = mutation_payload(empty_reason_operation)
                    empty_override["payload"]["jd_gate_override"] = True
                    empty_override["payload"]["override_reason"] = "   "
                    empty_response = context.request.post(
                        BASE_URL + "/api/mutations",
                        data=empty_override,
                    )
                    empty_body = empty_response.json()
                    if empty_response.status != 400 or "non-empty override_reason" not in empty_body.get("error", ""):
                        raise AssertionError(f"Expected empty override_reason rejection: {empty_body}")
                    set_judge_overlays(
                        page,
                        "REJECTED (400): jd_gate_override requires a non-empty override_reason",
                        "normal",
                    )
                    page.wait_for_timeout(25000)

                    override_command = mutation_payload(override_operation)
                    override_command["payload"]["jd_gate_override"] = True
                    override_command["payload"]["override_reason"] = OVERRIDE_REASON
                    override_response = context.request.post(
                        BASE_URL + "/api/mutations",
                        data=override_command,
                    )
                    override_body = override_response.json()
                    if override_response.status != 200 or override_body.get("status") != "applied":
                        raise AssertionError(f"Expected authorized override: {override_body}")

                    page.locator('[data-tab="integrity"]').click()
                    page.get_by_text("1 live applied mutation in this tenant").wait_for()
                    passed_count = page.locator('[data-count="passed"]')
                    if passed_count.text_content().strip() != "2":
                        raise AssertionError(f"Expected Passed count 2, got {passed_count.text_content()}")

                    live_entry = page.get_by_role(
                        "button", name=re.compile("hire employee applied")
                    )
                    live_entry.click()
                    page.get_by_text(OVERRIDE_REASON, exact=True).wait_for()
                    page.get_by_text(re.compile(r"Actor")).wait_for()
                    page.get_by_text(re.compile(r"Recorded")).wait_for()
                    page.evaluate("window.scrollTo(0, 0)")
                    set_judge_overlays(
                        page,
                        "PASSED (200): Authorized override · reason mandatory · actor, reason & timestamp audited",
                        "normal",
                    )
                    page.wait_for_timeout(25000)

                    test_count, failed_count = run_tests()
                    passed_count_text = test_count - failed_count
                    set_notes(
                        page,
                        f"""
                        <div><strong>{passed_count_text}/{test_count} tests passed</strong></div>
                        <div><strong>Tenant boundary:</strong> every mutation resolves tenant_id from the authenticated session; audit and state stay tenant-scoped.</div>
                        <div><strong>Invariant boundary:</strong> mismatched JD levels block by default; overrides require an explicit, non-empty reason and are written to the audit snapshot.</div>
                        <div><strong>Known gaps:</strong> no Activity-tab synchronization; local prototype only; synthetic demo data; no production identity or external HRIS integration.</div>
                        """,
                    )
                    page.wait_for_timeout(20000)
                    video = page.video
                finally:
                    page.close()
                    context.close()
                    browser.close()

                recorded_video = Path(video.path())
                if recorded_video.resolve() != WEBM.resolve():
                    if WEBM.exists():
                        WEBM.unlink()
                    shutil.move(str(recorded_video), str(WEBM))

                subprocess.run(
                    [
                        "ffmpeg",
                        "-y",
                        "-i",
                        str(WEBM),
                        "-c:v",
                        "libx264",
                        "-pix_fmt",
                        "yuv420p",
                        "-r",
                        "30",
                        "-movflags",
                        "+faststart",
                        "-an",
                        str(MP4),
                    ],
                    check=True,
                )
        finally:
            stop_server(process)

    print(f"JD_LEVEL_MISMATCH 400: PASS — {blocked_body.get('error')}")
    print(f"Empty override reason 400: PASS — {empty_body.get('error')}")
    print(f"Authorized override 200: PASS — {override_body.get('status')}")
    print(f"Test count: {test_count} · Passed: {passed_count_text} · Failed: {failed_count}")
    print(f"Judge MP4: {MP4.relative_to(ROOT)}")
    print("LinkedIn MP4 untouched.")


if __name__ == "__main__":
    main()

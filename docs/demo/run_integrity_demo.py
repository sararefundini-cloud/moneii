#!/usr/bin/env python3
"""Run an isolated Gerah gate demo and capture the Integrity Center UI."""

from __future__ import annotations

import json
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
BLOCKED_SCREENSHOT = OUTPUT / "gerah-integrity-center-blocked.png"
OVERRIDE_SCREENSHOT = OUTPUT / "gerah-integrity-center-authorized-override.png"
VIDEO = OUTPUT / "gerah-hris-v3-source.webm"
LINKEDIN_VIDEO = OUTPUT / "gerah-hris-v3.mp4"


def set_demo_caption(page, text: str) -> None:
    page.evaluate(
        """text => {
            let caption = document.getElementById("gerah-demo-caption");
            if (!caption) {
                caption = document.createElement("div");
                caption.id = "gerah-demo-caption";
                Object.assign(caption.style, {
                    position: "fixed",
                    left: "0",
                    right: "0",
                    bottom: "0",
                    zIndex: "2147483647",
                    minHeight: "92px",
                    display: "flex",
                    alignItems: "center",
                    justifyContent: "center",
                    boxSizing: "border-box",
                    padding: "18px 32px",
                    background: "#1e293b",
                    color: "#ffffff",
                    fontFamily: "system-ui, -apple-system, Segoe UI, sans-serif",
                    fontSize: "clamp(18px, 1.55vw, 28px)",
                    fontWeight: "700",
                    lineHeight: "1.25",
                    textAlign: "center",
                    boxShadow: "0 -4px 18px rgba(15, 23, 42, 0.28)"
                });
                document.body.appendChild(caption);
            }
            caption.textContent = text;
        }""",
        text,
    )


def assert_port_free() -> None:
    with socket.socket() as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(("127.0.0.1", 8765))
        except OSError as exc:
            raise RuntimeError(
                "Port 8765 is already in use; stop that server before this demo."
            ) from exc


def wait_for_credentials(process: subprocess.Popen[str]) -> tuple[str, queue.Queue[str]]:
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
            return match.group(1), lines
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


def stop_server(process: subprocess.Popen[str]) -> None:
    if process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


def main() -> None:
    assert_port_free()
    OUTPUT.mkdir(parents=True, exist_ok=True)
    operation_id = f"demo-level-fit-{uuid4().hex[:10]}"
    override_reason = "Interview demo: HR leadership approved a documented exception."

    with tempfile.TemporaryDirectory(prefix="gerah-integrity-demo-") as temp_dir:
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
            password, _ = wait_for_credentials(process)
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
                    set_demo_caption(
                        page,
                        "Gerah: Enterprise HRIS Write-Path Firewall",
                    )
                    page.wait_for_timeout(1000)

                    blocked_finding = page.get_by_role(
                        "button", name=re.compile("Junior-level hire linked to a senior JD")
                    )
                    blocked_finding.click()
                    page.get_by_role("heading", name="Why was this blocked?").wait_for()
                    page.get_by_text("JD_LEVEL_MISMATCH").wait_for()
                    set_demo_caption(
                        page,
                        "BLOCKED (400): JD_LEVEL_MISMATCH — "
                        "Junior hire linked to Senior JD stopped before commit",
                    )
                    BLOCKED_SCREENSHOT.parent.mkdir(parents=True, exist_ok=True)
                    page.screenshot(path=str(BLOCKED_SCREENSHOT))
                    page.wait_for_timeout(5000)

                    blocked_response = context.request.post(
                        BASE_URL + "/api/mutations",
                        data=mutation_payload(operation_id),
                    )
                    blocked_body = blocked_response.json()
                    if blocked_response.status != 400:
                        raise AssertionError(
                            f"Expected blocked mutation (400), got "
                            f"{blocked_response.status}: {blocked_body}"
                        )
                    blocked_reason = blocked_body.get("error", "")
                    if "JD_LEVEL_MISMATCH" not in blocked_reason:
                        raise AssertionError(
                            f"Missing JD_LEVEL_MISMATCH policy error: {blocked_body}"
                        )
                    page.wait_for_timeout(5000)

                    override_command = mutation_payload(operation_id + "-override")
                    override_command["payload"]["jd_gate_override"] = True
                    override_command["payload"]["override_reason"] = override_reason
                    override_response = context.request.post(
                        BASE_URL + "/api/mutations",
                        data=override_command,
                    )
                    override_body = override_response.json()
                    if override_response.status != 200 or override_body.get("status") != "applied":
                        raise AssertionError(
                            f"Expected authorized override to apply: {override_body}"
                        )

                    audited_reason = override_body["result"]["jd_gate"][
                        "jd_gate_override"
                    ]["reason"]
                    if audited_reason != override_reason:
                        raise AssertionError(
                            "Override reason was not present in the applied mutation."
                        )
                    page.locator('[data-tab="integrity"]').click()
                    page.get_by_text("1 live applied mutation in this tenant").wait_for()
                    page.evaluate("window.scrollTo(0, 0)")
                    page.get_by_text("1 live applied mutation in this tenant").wait_for()
                    passed_count = page.locator('[data-count="passed"]')
                    if passed_count.text_content().strip() != "2":
                        passed_count.wait_for(timeout=12000)
                        if passed_count.text_content().strip() != "2":
                            raise AssertionError(
                                f"Expected Passed count 2 after override, got "
                                f"{passed_count.text_content()}"
                            )
                    live_entry = page.get_by_role(
                        "button", name=re.compile("hire employee applied")
                    )
                    live_entry.click()
                    page.get_by_text(override_reason, exact=True).wait_for()
                    set_demo_caption(
                        page,
                        "PASSED (200): Authorized override applied with mandatory "
                        "reason & JSON audit snapshot",
                    )
                    page.evaluate("window.scrollTo(0, 0)")
                    page.screenshot(path=str(OVERRIDE_SCREENSHOT))
                    page.wait_for_timeout(6000)
                    video = page.video
                finally:
                    page.close()
                    context.close()
                    browser.close()

                recorded_video = Path(video.path())
                if recorded_video.resolve() != VIDEO.resolve():
                    if VIDEO.exists():
                        VIDEO.unlink()
                    shutil.move(str(recorded_video), str(VIDEO))

                subprocess.run(
                    [
                        "ffmpeg",
                        "-y",
                        "-i",
                        str(VIDEO),
                        "-c:v",
                        "libx264",
                        "-pix_fmt",
                        "yuv420p",
                        "-r",
                        "30",
                        "-movflags",
                        "+faststart",
                        "-an",
                        str(LINKEDIN_VIDEO),
                    ],
                    check=True,
                )
        finally:
            stop_server(process)

    print(f"BLOCKED: HTTP {blocked_response.status} · {blocked_reason}")
    print(
        "PASSED: HTTP "
        f"{override_response.status} · {override_body['status']} · "
        f"audit override reason: {audited_reason}"
    )
    print(f"Screenshot (blocked gate): {BLOCKED_SCREENSHOT.relative_to(ROOT)}")
    print(f"Screenshot (audited override): {OVERRIDE_SCREENSHOT.relative_to(ROOT)}")
    print(f"Video: {VIDEO.relative_to(ROOT)}")
    print(f"LinkedIn MP4: {LINKEDIN_VIDEO.relative_to(ROOT)}")
    print("Server stopped; demo used a temporary SQLite database.")
    print("\nReproduce with:")
    print("  python -m pip install playwright")
    print("  sudo -A python -m playwright install-deps chromium")
    print("  python -m playwright install chromium")
    print("  python docs/demo/run_integrity_demo.py")


if __name__ == "__main__":
    main()

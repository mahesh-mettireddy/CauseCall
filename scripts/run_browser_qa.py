#!/usr/bin/env python3
"""Playwright real-browser QA harness across desktop, tablet, and mobile viewports."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

REPO_ROOT = Path(__file__).resolve().parents[1]

VIEWPORTS: tuple[tuple[str, int, int], ...] = (
    ("1440x900", 1440, 900),
    ("768x1024", 768, 1024),
    ("360x800", 360, 800),
)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _wait_for_shell(page: Any, timeout_ms: int) -> tuple[int, bool]:
    """Wait for immediate shell content (<2s target) with zero stuck spinner."""
    t0 = time.perf_counter()
    page.wait_for_function(
        """() => {
            const root = document.querySelector('#root') || document.body;
            if (!root) return false;
            const text = (root.innerText || '').trim();
            return text.length > 20;
        }""",
        timeout=timeout_ms,
    )
    load_ms = int((time.perf_counter() - t0) * 1000)

    # Allow transient boot micro-tasks to settle, then verify no stuck loading overlay
    page.wait_for_timeout(300)
    stuck_spinner = bool(
        page.evaluate(
            """() => {
                const blockers = document.querySelectorAll('[aria-busy="true"], [data-testid="loading-overlay"], [data-loading="true"]');
                for (const el of blockers) {
                    const style = window.getComputedStyle(el);
                    if (style.display !== 'none' && style.visibility !== 'hidden' && el.getBoundingClientRect().width > 0) {
                        return true;
                    }
                }
                return false;
            }"""
        )
    )
    return load_ms, stuck_spinner


def _launch_browser(playwright_ctx: Any, *, is_loopback: bool = False) -> Any:
    """Launch headless Chromium, falling back to system Chrome or Edge when bundled browser is absent."""
    errors: list[str] = []
    launch_args = ["--no-proxy-server"] if is_loopback else []
    for kwargs in (
        {"headless": True, "args": launch_args},
        {"headless": True, "channel": "chrome", "args": launch_args},
        {"headless": True, "channel": "msedge", "args": launch_args},
    ):
        try:
            return playwright_ctx.chromium.launch(**kwargs)
        except Exception as exc:
            errors.append(f"{kwargs}: {exc}")
    raise RuntimeError("Unable to launch headless Chromium/Chrome/Edge: " + " | ".join(errors))


def _maybe_unlock_session(page: Any, access_code: str | None) -> None:
    """Authenticate reviewer session modal if access code is configured or needed."""
    if not access_code:
        # Check if already Active/Reviewer or Guest Read-Only auto-bootstrapped
        if page.locator('header button:has-text("Active"), header button:has-text("Reviewer")').count() > 0:
            return
        start_rev = page.locator('button:has-text("Start Session"), button:has-text("Start Reviewer Session")').first
        if start_rev.count() > 0 and start_rev.is_visible():
            start_rev.click()
            page.wait_for_timeout(400)
        return

    # Ensure modal is open when explicit access code is supplied
    code_input = page.locator('#access-code-input, input[type="password"]').first
    if code_input.count() == 0 or not code_input.is_visible():
        session_btn = page.locator(
            'header button:has-text("Guest"), header button:has-text("Session"), header button:has-text("Active"), header button:has-text("Reviewer")'
        ).first
        if session_btn.count() > 0 and session_btn.is_visible():
            session_btn.click()
            page.wait_for_timeout(250)

    code_input = page.locator('#access-code-input, input[type="password"]').first
    if code_input.count() > 0 and code_input.is_visible():
        code_input.fill(access_code)
        submit = page.locator('button:has-text("Start Reviewer Session"), button[type="submit"]').first
        if submit.count() > 0 and submit.is_visible():
            submit.click()
            page.wait_for_timeout(500)


def _navigate_screen(page: Any, label: str) -> bool:
    """Navigate to Workspace, Incidents, or Sandbox via primary header tabs or mobile nav drawer."""
    pattern = re.compile(rf"^\s*{re.escape(label)}\s*$", re.IGNORECASE)
    header_nav = page.locator('header nav[aria-label="Primary sections"], header [role="tablist"], header nav')
    for role in ("tab", "button", "link"):
        loc = header_nav.get_by_role(role, name=pattern)
        if loc.count() > 0 and loc.first.is_visible():
            loc.first.click()
            page.wait_for_timeout(250)
            return True

    # Mobile (<768px): open mobile navigation drawer and click inside it
    menu_btn = page.locator(
        'button[aria-label="Open navigation menu"], button[aria-label*="navigation" i], button[aria-label*="menu" i], button:has-text("Menu")'
    ).first
    if menu_btn.count() > 0 and menu_btn.is_visible():
        menu_btn.click()
        page.wait_for_timeout(250)
        drawer = page.locator('[role="dialog"][aria-label="Mobile navigation"], [role="dialog"]').first
        if drawer.count() > 0 and drawer.is_visible():
            for role in ("button", "link", "tab"):
                loc = drawer.get_by_role(role, name=pattern)
                if loc.count() > 0 and loc.first.is_visible():
                    loc.first.click()
                    page.wait_for_timeout(250)
                    return True
    return False


def _check_no_horizontal_overflow(page: Any) -> dict[str, Any]:
    metrics = page.evaluate(
        """() => ({
            scrollWidth: document.documentElement.scrollWidth,
            clientWidth: document.documentElement.clientWidth,
        })"""
    )
    return {
        "ok": metrics["scrollWidth"] <= metrics["clientWidth"],
        **metrics,
    }


def _check_keyboard_tab_focus(page: Any) -> dict[str, Any]:
    focused: list[str] = []
    for _ in range(6):
        page.keyboard.press("Tab")
        page.wait_for_timeout(60)
        active = page.evaluate(
            """() => {
                const el = document.activeElement;
                if (!el) return 'NONE';
                return `${el.tagName}:${el.getAttribute('aria-label') || (el.innerText || '').trim().slice(0, 30) || el.id || ''}`;
            }"""
        )
        focused.append(active)
    non_body = [item for item in focused if not item.startswith("BODY") and item != "NONE"]
    return {
        "ok": len(set(non_body)) >= 2,
        "focused_sequence": focused,
    }


def _execute_sandbox_transaction_in_ui(page: Any, timeout_ms: int) -> dict[str, Any]:
    """Trigger a real sandbox transaction inside the Sandbox screen."""
    clock_select = page.locator('#sb-clock-case, select[id*="clock" i], select[name*="clock" i], select[aria-label*="clock" i]').first
    if clock_select.count() > 0 and clock_select.is_visible():
        options = clock_select.locator('option[value="early_morning_ist"]')
        if options.count() > 0:
            clock_select.select_option("early_morning_ist")

    exec_btn = page.locator(
        'main button:has-text("Execute Sandbox Transfer"), main button:has-text("Execute"), main button:has-text("Run"), main button:has-text("Submit")'
    ).first
    if exec_btn.count() == 0 or not exec_btn.is_visible():
        return {"ok": False, "reason": "Sandbox execute button not found"}

    before_text = page.locator("main").inner_text() if page.locator("main").count() > 0 else page.locator("body").inner_text()
    exec_btn.click()

    deadline = time.monotonic() + (timeout_ms / 1000.0)
    matched = False
    while time.monotonic() < deadline:
        page.wait_for_timeout(250)
        now_text = page.locator("main").inner_text() if page.locator("main").count() > 0 else page.locator("body").inner_text()
        if (
            now_text != before_text
            and "Executing Transfer" not in now_text
            and re.search(r"(TXN-[A-Z0-9-]+|INC-[A-Za-z0-9]+|trace-[A-Za-z0-9-]+|CUTOFF_EXCEEDED)", now_text)
        ):
            page.wait_for_timeout(150)
            matched = True
            break

    return {
        "ok": matched,
        "notes": "Sandbox UI transaction output rendered" if matched else "Timed out waiting for sandbox transaction output",
    }


def run_browser_qa(
    *,
    base_url: str,
    out_dir: Path,
    access_code: str | None = None,
    timeout_ms: int = 10000,
) -> dict[str, Any]:
    """Execute Playwright browser QA across 1440x900, 768x1024, and 360x800 viewports."""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        return {
            "schema_version": 1,
            "timestamp_utc": _utc_now(),
            "base_url": base_url,
            "status": "BLOCKED",
            "error": f"playwright is not installed in {sys.executable}: {exc}",
        }

    base_url = base_url.rstrip("/")
    out_dir.mkdir(parents=True, exist_ok=True)
    viewport_results: list[dict[str, Any]] = []

    is_loopback = any(host in base_url.lower() for host in ("127.0.0.1", "localhost"))
    with sync_playwright() as p:
        browser = _launch_browser(p, is_loopback=is_loopback)
        try:
            for label, width, height in VIEWPORTS:
                context = browser.new_context(viewport={"width": width, "height": height})
                page = context.new_page()
                console_errors: list[str] = []
                page_errors: list[str] = []

                page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
                page.on("pageerror", lambda err: page_errors.append(str(err)))

                t_nav = time.perf_counter()
                page.goto(base_url, wait_until="domcontentloaded", timeout=timeout_ms)
                nav_ms = int((time.perf_counter() - t_nav) * 1000)
                shell_wait_ms, stuck_spinner = _wait_for_shell(page, timeout_ms)
                total_shell_ms = nav_ms + shell_wait_ms

                _maybe_unlock_session(page, access_code)

                screens_checked: dict[str, Any] = {}
                for screen_name in ("Workspace", "Incidents", "Sandbox"):
                    nav_ok = _navigate_screen(page, screen_name)
                    overflow = _check_no_horizontal_overflow(page)
                    shot_path = out_dir / f"{label}-{screen_name.lower()}.png"
                    page.screenshot(path=str(shot_path), full_page=False)
                    screens_checked[screen_name] = {
                        "navigated": nav_ok,
                        "overflow": overflow,
                        "screenshot": str(shot_path.name),
                    }

                tab_focus = _check_keyboard_tab_focus(page)

                sandbox_exec: dict[str, Any] | None = None
                if label == "1440x900":
                    _navigate_screen(page, "Sandbox")
                    sandbox_exec = _execute_sandbox_transaction_in_ui(page, timeout_ms)
                    exec_shot = out_dir / f"{label}-sandbox-executed.png"
                    page.screenshot(path=str(exec_shot), full_page=False)
                    sandbox_exec["screenshot"] = exec_shot.name

                all_screens_ok = all(
                    item["navigated"] and item["overflow"]["ok"]
                    for item in screens_checked.values()
                )
                vp_ok = (
                    total_shell_ms < 2000
                    and not stuck_spinner
                    and len(console_errors) == 0
                    and len(page_errors) == 0
                    and all_screens_ok
                    and tab_focus["ok"]
                    and (sandbox_exec is None or sandbox_exec["ok"])
                )

                viewport_results.append(
                    {
                        "viewport": label,
                        "status": "PASS" if vp_ok else "FAIL",
                        "shell_load_ms": total_shell_ms,
                        "stuck_spinner": stuck_spinner,
                        "console_errors": console_errors,
                        "page_errors": page_errors,
                        "screens": screens_checked,
                        "keyboard_tab_focus": tab_focus,
                        "sandbox_execution": sandbox_exec,
                    }
                )
                context.close()
        finally:
            browser.close()

    overall_ok = all(vp["status"] == "PASS" for vp in viewport_results)
    report = {
        "schema_version": 1,
        "timestamp_utc": _utc_now(),
        "base_url": base_url,
        "out_dir": str(out_dir),
        "status": "PASS" if overall_ok else "FAIL",
        "viewports": viewport_results,
    }
    report_path = out_dir / "browser-qa-report.json"
    report_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return report


def main(argv: Iterable[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Playwright browser QA runner for CauseCall.")
    parser.add_argument("--base-url", default="http://127.0.0.1:8080", help="Target CauseCall base URL.")
    parser.add_argument("--access-code", default=os.getenv("CAUSECALL_REVIEWER_ACCESS_CODE"), help="Optional reviewer access code.")
    parser.add_argument("--out-dir", type=Path, default=REPO_ROOT / "evidence" / "screenshots", help="Directory for screenshots and report.")
    parser.add_argument("--timeout-ms", type=int, default=10000, help="Navigation and element timeout in milliseconds.")
    args = parser.parse_args(list(argv) if argv is not None else None)

    report = run_browser_qa(
        base_url=args.base_url,
        out_dir=args.out_dir,
        access_code=args.access_code,
        timeout_ms=args.timeout_ms,
    )
    print(json.dumps(report, indent=2))
    if report["status"] == "PASS":
        return 0
    return 2 if report["status"] == "BLOCKED" else 1


if __name__ == "__main__":
    sys.exit(main())

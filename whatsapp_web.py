"""WhatsApp Web automation via Playwright.

Automatically opens customer chats, attaches PNG image receipts, and pre-fills messages
so the staff member only needs to click 'Send'.

Uses a persistent browser profile so the QR code login is only needed once.
"""
from __future__ import annotations

import logging
import os
import queue
import re
import sys
import threading
import time
import urllib.parse
from pathlib import Path
from typing import Callable

LOGGER = logging.getLogger(__name__)

# ── Config ────────────────────────────────────────────────────────────────────

# Persistent Chromium profile — kept unchanged so existing logins survive upgrades.
_PROFILE_DIR = Path.home() / ".victory_laundry_wa_profile"

# Timeouts
_LOGIN_CHECK_MS   = 25_000   # wait to detect chat list or QR code on cold load
_QR_WAIT_MS       = 120_000  # 2 min for user to scan QR code
_SPA_CHAT_LOAD_MS = 6_000    # fast in-SPA navigation wait before falling back
_CHAT_LOAD_MS     = 25_000   # full navigation fallback wait
_ATTACH_READY_MS  = 10_000   # wait for attachment preview after upload
_SEND_TIMEOUT_MS  = 8_000    # max wait for the send button to appear
_PW_CALL_TIMEOUT  = 180.0    # hard cap on any queued worker call (seconds)

# Selectors — ordered for resilience against WhatsApp Web DOM updates
_SEL_CHAT_SIDE = (
    "[data-testid='chat-list'],"
    "div[aria-label='Chat list'],"
    "div[aria-label='Chats'],"
    "#pane-side"
)
_SEL_COMPOSER = (
    "footer div[contenteditable='true'],"
    "div[data-testid='conversation-compose-box-input'],"
    "div[contenteditable='true'][data-tab='10']"
)
_SEL_CHAT_HEADER = (
    "#main header span[dir='auto'],"
    "#main header [data-testid='conversation-info-header-chat-title'],"
    "#main header h2"
)
_SEL_ATTACH_BTN = (
    "span[data-icon='plus'],"
    "span[data-icon='attach-menu-plus'],"
    "button[aria-label='Attach'],"
    "button[title='Attach']"
)
_SEL_SEND_BTN = (
    "button[aria-label='Send'],"
    "button[data-testid='send'],"
    "span[data-icon='send'],"
    "button[aria-label='Send message']"
)
_SEL_ATTACH_PREVIEW = (
    "div[data-testid='media-caption-input'],"   # image/video caption box
    "div[aria-label='Add a caption'],"           # caption box aria label fallback
    "div[data-testid='upload-progress'],"        # upload in progress
    "span[data-icon='send'],"                    # send button on preview
    "button[aria-label='Send']"                  # send button fallback
)
_SEL_QR = "canvas, div[data-ref], [data-testid='qrcode']"

_CHROMIUM_ARGS = [
    "--disable-notifications",
    "--no-first-run",
    "--no-default-browser-check",
    "--disable-background-timer-throttling",
    "--disable-renderer-backgrounding",
    "--disable-backgrounding-occluded-windows",
    "--disable-dev-shm-usage",
    "--disable-extensions",
    "--disable-sync",
]


# ── Custom exceptions ─────────────────────────────────────────────────────────

class WhatsAppWebError(RuntimeError):
    """Base class for WhatsApp Web automation failures."""


class PhoneNumberError(WhatsAppWebError):
    """The phone number cannot be used."""


class QRScanTimeout(WhatsAppWebError):
    """QR scan timed out — user did not log in within 2 minutes."""


class ChatLoadError(WhatsAppWebError):
    """Chat window did not load in time."""


# ── Error classification helper ───────────────────────────────────────────────

def is_user_closed_error(exc: Exception) -> bool:
    """Return True only when the user closed the WhatsApp tab/window manually.

    Avoids matching unrelated startup/lock errors that happen to contain the
    word 'browser'.
    """
    err = str(exc).lower()
    patterns = (
        "target page, context or browser has been closed",
        "target closed",
        "browser tab was closed",
        "page has been closed",
        "context has been closed",
    )
    return any(p in err for p in patterns)


# ── Phone / file helpers ──────────────────────────────────────────────────────

def _normalise_phone(phone_number: str) -> str:
    raw = str(phone_number or "").strip()
    digits = "".join(re.findall(r"\d", raw))
    if raw.startswith("00"):
        digits = digits[2:]
    if len(digits) == 10:
        digits = "91" + digits
    if not 8 <= len(digits) <= 15:
        raise PhoneNumberError(
            "Enter a valid WhatsApp number with country code, "
            "or a 10-digit Indian mobile number."
        )
    return digits


def _validate_image(image_path: str) -> Path:
    path = Path(image_path).expanduser().resolve()
    if path.suffix.lower() not in (".png", ".jpg", ".jpeg"):
        raise WhatsAppWebError("The receipt must be an image file (.png, .jpg, .jpeg).")
    if not path.is_file():
        raise WhatsAppWebError(f"Receipt image not found: {path}")
    return path


# ── QR notification callback (main-thread safe) ───────────────────────────────

_qr_prompt_callback: Callable[[], None] | None = None
_qr_callback_lock = threading.Lock()


def set_qr_prompt_callback(callback: Callable[[], None] | None) -> None:
    """Register a thread-safe callback invoked when QR login is required.

    The callback is responsible for marshaling any GUI work onto the Tkinter
    main thread (e.g., via root.after(0, ...)) and must not block the caller.
    """
    global _qr_prompt_callback
    with _qr_callback_lock:
        _qr_prompt_callback = callback


def _show_qr_dialog_main_thread() -> None:
    """Display a non-blocking Tkinter info dialog on the main thread."""
    try:
        import tkinter as tk
        from tkinter import messagebox
        root = getattr(tk, "_default_root", None)
        if root is None or not root.winfo_exists():
            return
        messagebox.showinfo(
            "WhatsApp Web — Initial Login Required",
            "A browser window has opened for WhatsApp Web.\n\n"
            "Please scan the QR code with your phone to log in.\n"
            "This is only needed once — your session stays logged in.\n\n"
            "Your chat will open automatically as soon as you scan.",
            parent=root,
        )
    except Exception as exc:
        LOGGER.warning("Could not show QR dialog on main thread: %s", exc)


def _notify_qr_required() -> None:
    """Trigger the QR login notice without blocking or deadlocking the worker."""
    with _qr_callback_lock:
        cb = _qr_prompt_callback
    if cb is not None:
        try:
            cb()
            return
        except Exception as exc:
            LOGGER.warning("QR prompt callback failed: %s", exc)

    # Fallback: schedule onto Tkinter's main thread — never invoke Tk directly here.
    try:
        import tkinter as tk
        root = getattr(tk, "_default_root", None)
        if root is not None:
            root.after(0, _show_qr_dialog_main_thread)
    except Exception as exc:
        LOGGER.warning("Could not schedule QR dialog: %s", exc)


# ── Playwright Lifecycle ──────────────────────────────────────────────────────

_context = None   # playwright BrowserContext (persistent)
_playwright = None

_pw_task_q: queue.Queue = queue.Queue()
_pw_worker: threading.Thread | None = None
_pw_worker_lock = threading.Lock()
_prewarm_lock = threading.Lock()
_prewarm_in_flight = False

# Pre-import greenlet and playwright.sync_api on the MAIN thread at module load
# time so their DLLs are already in sys.modules when the background worker thread
# uses them.
try:
    import greenlet as _greenlet_preload  # noqa: F401
    from playwright.sync_api import sync_playwright as _sw_preload  # noqa: F401
except Exception:
    pass


def _pw_worker_loop() -> None:
    while True:
        result_q, fn, args, kwargs = _pw_task_q.get()
        try:
            res = fn(*args, **kwargs)
            if result_q is not None:
                result_q.put((None, res))
        except Exception as exc:  # noqa: BLE001
            LOGGER.exception("Playwright worker error in %s", getattr(fn, "__name__", fn))
            if result_q is not None:
                result_q.put((exc, None))


def _ensure_pw_worker() -> None:
    global _pw_worker
    with _pw_worker_lock:
        if _pw_worker is None or not _pw_worker.is_alive():
            _pw_worker = threading.Thread(
                target=_pw_worker_loop, daemon=True, name="whatsapp-pw-worker"
            )
            _pw_worker.start()


def _run_pw(fn, *args, timeout: float = _PW_CALL_TIMEOUT, **kwargs):
    _ensure_pw_worker()
    result_q: queue.Queue = queue.Queue(maxsize=1)
    _pw_task_q.put((result_q, fn, args, kwargs))
    try:
        exc, result = result_q.get(timeout=timeout)
    except queue.Empty as exc:
        raise WhatsAppWebError(
            "WhatsApp Web did not respond in time. "
            "Please check the browser window and internet connection, then try again."
        ) from exc
    if exc is not None:
        raise exc
    return result


def _get_bundled_chromium_path() -> str | None:
    """Return the bundled Chromium executable when running from PyInstaller."""
    if getattr(sys, "frozen", False):
        base_dir = os.path.dirname(sys.executable)
        chromium = os.path.join(
            base_dir,
            "_internal",
            "chromium",
            "chrome-win64",
            "chrome.exe",
        )
        if os.path.exists(chromium):
            return chromium
    return None


def _clear_stale_profile_locks() -> bool:
    """Best-effort removal of stale Chromium Singleton lock files after a crash.

    On Windows, a lock file held by a live Chromium process cannot be deleted,
    so this safely removes only leftover lock files.
    """
    removed = False
    for name in ("SingletonLock", "SingletonSocket", "SingletonCookie"):
        lock_file = _PROFILE_DIR / name
        if lock_file.exists():
            try:
                lock_file.unlink()
                removed = True
                LOGGER.info("Removed stale profile lock file: %s", lock_file)
            except Exception:
                pass
    return removed


def _reset_driver() -> None:
    """Reset cached context and Playwright driver references safely."""
    global _context, _playwright
    if _context is not None:
        try:
            _context.close()
        except Exception:
            pass
        _context = None
    if _playwright is not None:
        try:
            _playwright.stop()
        except Exception:
            pass
        _playwright = None


def _find_local_ms_playwright_chromium() -> str | None:
    """Return the newest installed Chromium under %LOCALAPPDATA%\\ms-playwright."""
    local_app = os.environ.get("LOCALAPPDATA", "")
    if not local_app:
        return None
    root = Path(local_app) / "ms-playwright"
    if not root.is_dir():
        return None
    candidates = sorted(
        root.glob("chromium-*/chrome-win64/chrome.exe"),
        reverse=True,
    )
    for cand in candidates:
        if cand.is_file():
            return str(cand)
    return None


def _build_launch_strategies(pw=None) -> list[tuple[str, dict]]:
    """Return ordered Chromium launch strategies (most reliable first)."""
    bundled = _get_bundled_chromium_path()
    if bundled:
        return [
            ("bundled Chromium", {"executable_path": bundled}),
            ("Google Chrome", {"channel": "chrome"}),
        ]
    if getattr(sys, "frozen", False):
        return [
            ("Google Chrome", {"channel": "chrome"}),
            ("Playwright Chromium", {}),
        ]

    strategies: list[tuple[str, dict]] = []
    expected_exists = False
    expected_path = ""
    if pw is not None:
        try:
            expected_path = pw.chromium.executable_path or ""
            expected_exists = bool(expected_path) and os.path.exists(expected_path)
        except Exception:
            expected_exists = False

    if expected_exists:
        strategies.append(("Playwright Chromium", {}))
    else:
        local_chromium = _find_local_ms_playwright_chromium()
        if local_chromium:
            strategies.append((f"local Chromium ({Path(local_chromium).parent.parent.name})", {"executable_path": local_chromium}))

    strategies.append(("Google Chrome", {"channel": "chrome"}))
    return strategies


def _get_context():
    """Return (or create) the long-lived persistent Playwright context."""
    global _context, _playwright

    if _context is not None:
        try:
            if not _context.is_closed():
                return _context
            LOGGER.debug("Previous browser context was closed — restarting driver.")
        except Exception:
            LOGGER.debug("Previous browser context is dead — restarting driver.")
        _reset_driver()

    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        raise WhatsAppWebError(
            "Playwright is not installed.\n\n"
            "Run:  pip install playwright\n"
            "Then: playwright install chromium"
        ) from exc

    _PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    LOGGER.info("Launching persistent WhatsApp profile at %s", _PROFILE_DIR)

    launch_args = {
        "user_data_dir": str(_PROFILE_DIR),
        "headless": False,
        "slow_mo": 0,
        "args": list(_CHROMIUM_ARGS),
        "no_viewport": True,
        "ignore_default_args": ["--enable-automation"],
    }

    last_exc: Exception | None = None
    lock_retried = False

    for attempt in range(2):
        if _playwright is None:
            _playwright = sync_playwright().start()

        strategies = _build_launch_strategies(_playwright)
        for label, extra in strategies:
            try:
                LOGGER.info("Trying to launch %s...", label)
                ctx = _playwright.chromium.launch_persistent_context(
                    **launch_args,
                    **extra,
                )
                _context = ctx
                LOGGER.info("Launched %s successfully.", label)
                return ctx
            except Exception as exc:
                last_exc = exc
                LOGGER.warning("Failed to launch %s: %s", label, exc)
                err_low = str(exc).lower()
                if not lock_retried and any(
                    k in err_low
                    for k in ("singleton", "profile appears to be in use", "already in use", "process_singleton")
                ):
                    if _clear_stale_profile_locks():
                        lock_retried = True
                        try:
                            ctx = _playwright.chromium.launch_persistent_context(
                                **launch_args,
                                **extra,
                            )
                            _context = ctx
                            LOGGER.info("Launched %s after clearing stale profile lock.", label)
                            return ctx
                        except Exception as retry_exc:
                            last_exc = retry_exc
                            LOGGER.warning("Retry after clearing lock failed for %s: %s", label, retry_exc)

        # Restart driver once before giving up
        if attempt == 0:
            _reset_driver()

    err_text = str(last_exc or "unknown error")
    if any(k in err_text.lower() for k in ("singleton", "profile appears to be in use", "already in use")):
        raise WhatsAppWebError(
            "The WhatsApp Web browser profile is already locked by another open browser window.\n\n"
            "Please close the existing WhatsApp browser window (or check Task Manager for chrome.exe) and try again."
        ) from last_exc
    raise WhatsAppWebError(
        f"Could not launch the WhatsApp Web browser.\n\nDetails: {err_text}"
    ) from last_exc


def _set_window_state(page, state: str) -> None:
    """Best-effort CDP call to minimize or restore the browser window."""
    cdp = None
    try:
        cdp = page.context.new_cdp_session(page)
        info = cdp.send("Browser.getWindowForTarget")
        window_id = info.get("windowId")
        if window_id is not None:
            cdp.send(
                "Browser.setWindowBounds",
                {"windowId": window_id, "bounds": {"windowState": state}},
            )
    except Exception:
        pass
    finally:
        if cdp is not None:
            try:
                cdp.detach()
            except Exception:
                pass


def _focus_page(page) -> None:
    """Restore browser window (if minimized) and bring WhatsApp tab to front."""
    _set_window_state(page, "normal")
    try:
        page.bring_to_front()
    except Exception:
        pass


def _get_page(bring_to_front: bool = True):
    """Return the WhatsApp Web page, reusing an existing tab if possible."""
    ctx = _get_context()
    try:
        for page in ctx.pages:
            if not page.is_closed() and "web.whatsapp.com" in (page.url or ""):
                if bring_to_front:
                    _focus_page(page)
                return page

        # Reuse initial blank tab if present to avoid extra empty tabs
        page = None
        for existing in ctx.pages:
            if not existing.is_closed() and (existing.url or "") in ("", "about:blank"):
                page = existing
                break
        if page is None:
            page = ctx.new_page()

        if bring_to_front:
            _focus_page(page)
        return page
    except Exception as exc:
        LOGGER.warning("Error getting page from context: %s", exc)
        raise WhatsAppWebError(
            "Could not open a WhatsApp Web browser tab. "
            "Please close the browser window and try again."
        ) from exc


# ── Pre-warming ───────────────────────────────────────────────────────────────

def _prewarm_core() -> None:
    global _prewarm_in_flight
    t0 = time.perf_counter()
    try:
        page = _get_page(bring_to_front=False)
        _set_window_state(page, "minimized")
        if "web.whatsapp.com" not in (page.url or ""):
            page.goto("https://web.whatsapp.com", wait_until="domcontentloaded", timeout=30_000)
        LOGGER.info("WhatsApp Web pre-warmed in %.2fs", time.perf_counter() - t0)
    except Exception as exc:
        # Pre-warming is strictly best-effort; never interrupt the user at startup.
        LOGGER.debug("WhatsApp Web pre-warm skipped/failed: %s", exc)
    finally:
        with _prewarm_lock:
            _prewarm_in_flight = False


def prewarm() -> None:
    """Start Chromium and load web.whatsapp.com in the background (non-blocking)."""
    global _prewarm_in_flight
    with _prewarm_lock:
        if _prewarm_in_flight:
            return
        _prewarm_in_flight = True
    _ensure_pw_worker()
    _pw_task_q.put((None, _prewarm_core, (), {}))


# ── Login / QR handling ───────────────────────────────────────────────────────

def _ensure_logged_in(page) -> None:
    """Ensure WhatsApp Web shows the chat list; notify user if QR login is needed."""
    if "web.whatsapp.com" not in (page.url or ""):
        page.goto("https://web.whatsapp.com", wait_until="domcontentloaded", timeout=30_000)

    combined_sel = f"{_SEL_CHAT_SIDE}, {_SEL_QR}"
    try:
        page.wait_for_selector(combined_sel, timeout=_LOGIN_CHECK_MS)
    except Exception as exc:
        # Check for "Use Here" takeover dialog before reporting a network timeout
        _check_session_conflict(page)
        raise WhatsAppWebError(
            "WhatsApp Web did not finish loading.\n\n"
            "Please check your internet connection and try again."
        ) from exc

    if page.query_selector(_SEL_CHAT_SIDE):
        LOGGER.debug("WhatsApp Web: already logged in.")
        return

    if page.query_selector(_SEL_QR):
        LOGGER.info("WhatsApp Web: QR scan required.")
        _focus_page(page)
        _notify_qr_required()
        try:
            page.wait_for_selector(_SEL_CHAT_SIDE, timeout=_QR_WAIT_MS)
            LOGGER.info("WhatsApp Web: login confirmed.")
            return
        except Exception as exc:
            raise QRScanTimeout(
                "WhatsApp Web login timed out after 2 minutes.\n"
                "Please scan the QR code in the browser window and try again."
            ) from exc

    _check_session_conflict(page)
    raise WhatsAppWebError(
        "WhatsApp Web is still loading or blocked. Please check the browser window and try again."
    )


def _check_session_conflict(page) -> None:
    """Raise a clear message if WhatsApp Web reports another active window."""
    try:
        body_text = (page.inner_text("body", timeout=1500) or "").lower()
    except Exception:
        return
    if "open in another window" in body_text or "open in another computer" in body_text:
        raise WhatsAppWebError(
            "WhatsApp Web is open in another window or browser.\n\n"
            "Please click 'Use Here' inside the WhatsApp browser window and try again."
        )


# ── Core navigation & attachment actions ──────────────────────────────────────

def _get_active_chat_header(page) -> str:
    try:
        el = page.query_selector(_SEL_CHAT_HEADER)
        return (el.inner_text(timeout=500) or "").strip() if el else ""
    except Exception:
        return ""


def _get_composer_text(page) -> str:
    try:
        el = page.query_selector(_SEL_COMPOSER)
        return (el.inner_text(timeout=500) or "").strip() if el else ""
    except Exception:
        return ""


def _check_chat_dialog_errors(page, phone: str) -> None:
    """Fail fast on invalid phone number dialogs instead of waiting 25 seconds."""
    try:
        dialog = page.query_selector("[data-testid='popup-contents'], div[role='dialog']")
        if not dialog:
            return
        text = (dialog.inner_text(timeout=500) or "").lower()
        if "invalid" in text and "phone" in text:
            # Close the popup cleanly so future operations are not blocked
            ok_btn = dialog.query_selector("button")
            if ok_btn:
                try:
                    ok_btn.click()
                except Exception:
                    pass
            raise PhoneNumberError(
                f"The phone number +{phone} is not registered on WhatsApp or is invalid."
            )
    except PhoneNumberError:
        raise
    except Exception:
        pass


def _try_in_spa_navigation(page, phone: str, encoded_text: str, raw_text: str) -> bool:
    """Open a chat inside the already-loaded WhatsApp Web SPA without full reload.

    Returns True only when we have positive confirmation that the target chat
    opened (so we never attach a receipt into the previously open customer's chat).
    """
    if not page.query_selector(_SEL_CHAT_SIDE):
        return False

    before_pages = len(page.context.pages)
    before_header = _get_active_chat_header(page)
    before_composer = _get_composer_text(page)
    header_tail = phone[-8:] if len(phone) >= 8 else phone
    text_snippet = "".join(raw_text.split())[:15].lower()

    spa_url = f"https://api.whatsapp.com/send?phone={phone}&text={encoded_text}"
    try:
        page.evaluate(
            """(href) => {
                const a = document.createElement('a');
                a.href = href;
                a.style.display = 'none';
                document.body.appendChild(a);
                a.click();
                a.remove();
            }""",
            spa_url,
        )
    except Exception as exc:
        LOGGER.debug("In-SPA link injection failed: %s", exc)
        return False

    deadline = time.monotonic() + (_SPA_CHAT_LOAD_MS / 1000.0)
    while time.monotonic() < deadline:
        # If WhatsApp Web popped open a new tab instead of routing in-SPA, abort cleanly.
        if len(page.context.pages) > before_pages:
            for extra_page in page.context.pages[before_pages:]:
                try:
                    extra_page.close()
                except Exception:
                    pass
            LOGGER.debug("In-SPA navigation opened a new tab; falling back to page.goto().")
            return False

        _check_chat_dialog_errors(page, phone)

        composer = page.query_selector(_SEL_COMPOSER)
        if composer:
            after_header = _get_active_chat_header(page)
            after_header_digits = re.sub(r"\D", "", after_header)
            header_changed = bool(after_header) and (after_header != before_header)
            header_matches_phone = bool(header_tail) and header_tail in after_header_digits

            if header_changed or header_matches_phone:
                if raw_text:
                    after_comp = "".join(_get_composer_text(page).split()).lower()
                    if text_snippet and text_snippet in after_comp:
                        LOGGER.debug("In-SPA chat switch confirmed for +%s", phone)
                        return True
                    # Give React a moment to populate the composer text
                    if header_changed and after_comp != "".join(before_composer.split()).lower():
                        page.wait_for_timeout(250)
                        return True
                    if header_matches_phone and time.monotonic() > deadline - 2.0:
                        return True
                else:
                    LOGGER.debug("In-SPA chat switch confirmed (no text) for +%s", phone)
                    return True

        page.wait_for_timeout(250)

    LOGGER.debug("In-SPA navigation did not confirm chat switch for +%s; falling back.", phone)
    return False


def _open_chat_url(page, phone: str, text: str = "") -> None:
    """Open WhatsApp Web chat for a phone number, preferring fast in-SPA navigation."""
    encoded_text = urllib.parse.quote(text, safe="")

    if "web.whatsapp.com" in (page.url or ""):
        if _try_in_spa_navigation(page, phone, encoded_text, text):
            page.wait_for_timeout(300)
            return

    url = f"https://web.whatsapp.com/send?phone={phone}&text={encoded_text}"
    LOGGER.debug("Navigating via page.goto to %s", url)
    page.goto(url, wait_until="domcontentloaded", timeout=30_000)

    deadline = time.monotonic() + (_CHAT_LOAD_MS / 1000.0)
    while time.monotonic() < deadline:
        _check_chat_dialog_errors(page, phone)
        if page.query_selector(_SEL_COMPOSER):
            return
        page.wait_for_timeout(300)

    _check_session_conflict(page)
    raise ChatLoadError(
        f"Chat for +{phone} did not load within "
        f"{_CHAT_LOAD_MS // 1000}s — check the phone number and internet connection."
    )


def _attach_images(page, image_paths) -> None:
    """Attach one or more images into WhatsApp Web using the Photos & videos input."""
    if isinstance(image_paths, (str, Path)):
        files = [str(Path(image_paths).expanduser().resolve())]
    else:
        files = [str(Path(p).expanduser().resolve()) for p in image_paths]

    if not files:
        return

    attached = False

    try:
        page.wait_for_selector(_SEL_COMPOSER, timeout=5_000)
    except Exception:
        pass

    # Method 1: Click Attach '+' menu -> 'Photos & videos' using Playwright file_chooser
    try:
        LOGGER.debug("Attempting Photos & videos attachment via Attach menu...")
        attach_btn = page.wait_for_selector(_SEL_ATTACH_BTN, timeout=5_000)
        if attach_btn:
            attach_btn.click()
            page.wait_for_timeout(500)

            img_option_sel = (
                "button[aria-label='Photos & videos'],"
                "button[aria-label='Photos & Videos'],"
                "button[aria-label*='Photos'],"
                "div[aria-label='Photos & videos'],"
                "div[aria-label='Photos & Videos'],"
                "li[aria-label='Photos & videos'],"
                "span[data-icon='attach-image'],"
                "span[data-icon='image'],"
                "span[data-icon='media'],"
                "li[data-testid='attach-image'],"
                "li:has-text('Photos & videos'),"
                "li:has-text('Photos & Videos')"
            )
            img_option = page.wait_for_selector(img_option_sel, timeout=5_000)
            if img_option:
                with page.expect_file_chooser(timeout=7_000) as fc_info:
                    img_option.click()
                fc_info.value.set_files(files)
                LOGGER.info("Attached %d image(s) via Photos & videos file chooser.", len(files))
                attached = True
    except Exception as exc:
        LOGGER.debug("File chooser method failed, trying DOM image input fallback: %s", exc)

    # Method 2 (Fallback): Target <input type="file"> accepting images and videos
    if not attached:
        try:
            page.wait_for_timeout(500)
            inputs = page.query_selector_all('input[type="file"]')
            target_input = None
            for inp in inputs:
                accept = (inp.get_attribute("accept") or "").lower()
                if "image" in accept and "video" in accept:
                    target_input = inp
                    break

            if target_input:
                page.evaluate(
                    "(el) => { el.style.cssText = 'display:block!important;opacity:1!important;visibility:visible!important;'; }",
                    target_input,
                )
                target_input.set_input_files(files)
                LOGGER.info("Attached %d image(s) via direct DOM image input.", len(files))
                attached = True
            else:
                attach_btn = page.query_selector(_SEL_ATTACH_BTN)
                if attach_btn:
                    attach_btn.click()
                    page.wait_for_timeout(600)
                    img_btn = page.query_selector(
                        "button[aria-label='Photos & videos'], button[aria-label='Photos & Videos'], "
                        "button[aria-label*='Photos'], span[data-icon='attach-image'], "
                        "span[data-icon='image'], li:has-text('Photos & videos')"
                    )
                    if img_btn:
                        with page.expect_file_chooser(timeout=5_000) as fc_info:
                            img_btn.click()
                        fc_info.value.set_files(files)
                        attached = True

            if not attached:
                raise WhatsAppWebError("Could not locate Photos & videos file input in WhatsApp Web.")
        except Exception as exc:
            raise WhatsAppWebError(f"Could not attach receipt image: {exc}") from exc

    try:
        page.wait_for_selector(_SEL_ATTACH_PREVIEW, timeout=_ATTACH_READY_MS)
        LOGGER.debug("Attachment preview visible.")
    except Exception:
        LOGGER.debug("Attachment preview loading slowly — please verify before pressing Send.")

    _focus_page(page)


def _attach_image(page, image_path: Path) -> None:
    return _attach_images(page, image_path)


# ── Public API ────────────────────────────────────────────────────────────────

def send_receipt(phone_number: str, image_path: str, message: str) -> None:
    return _run_pw(_send_receipt_core, phone_number, image_path, message)


def _send_receipt_core(phone_number: str, image_path: str, message: str) -> None:
    t0 = time.perf_counter()
    phone = _normalise_phone(phone_number)
    receipt = _validate_image(image_path)

    try:
        page = _get_page(bring_to_front=True)
        _ensure_logged_in(page)
        _open_chat_url(page, phone, message)
        _attach_image(page, receipt)
    except Exception as exc:
        if is_user_closed_error(exc):
            raise WhatsAppWebError("The browser tab was closed before the operation could finish.") from exc
        raise

    LOGGER.info("WhatsApp receipt prepared & attached in %.2fs", time.perf_counter() - t0)


def send_receipt_pages(phone_number: str, image_paths: list, message: str) -> None:
    return _run_pw(_send_receipt_pages_core, phone_number, image_paths, message)


def _send_receipt_pages_core(phone_number: str, image_paths: list, message: str) -> None:
    t0 = time.perf_counter()
    phone = _normalise_phone(phone_number)
    if not image_paths:
        return
    validated = [_validate_image(p) for p in image_paths]

    try:
        page = _get_page(bring_to_front=True)
        _ensure_logged_in(page)
        _open_chat_url(page, phone, message)
        _attach_images(page, validated)
        _focus_page(page)
    except Exception as exc:
        if is_user_closed_error(exc):
            raise WhatsAppWebError("The browser tab was closed before the operation could finish.") from exc
        raise

    LOGGER.info("WhatsApp %d-page receipt prepared & attached in %.2fs", len(validated), time.perf_counter() - t0)


def prepare_message(phone_number: str, message: str) -> None:
    return _run_pw(_prepare_message_core, phone_number, message)


def _prepare_message_core(phone_number: str, message: str) -> None:
    t0 = time.perf_counter()
    phone = _normalise_phone(phone_number)

    try:
        page = _get_page(bring_to_front=True)
        _ensure_logged_in(page)
        _open_chat_url(page, phone, message)
        _focus_page(page)
    except Exception as exc:
        if is_user_closed_error(exc):
            raise WhatsAppWebError("The browser tab was closed before the operation could finish.") from exc
        raise

    LOGGER.info("WhatsApp message prepared in %.2fs", time.perf_counter() - t0)


def send_message(phone_number: str, message: str) -> None:
    return _run_pw(_send_message_core, phone_number, message)


def _send_message_core(phone_number: str, message: str) -> None:
    t0 = time.perf_counter()
    phone = _normalise_phone(phone_number)

    try:
        page = _get_page(bring_to_front=True)
        _ensure_logged_in(page)
        _open_chat_url(page, phone, message)
        _focus_page(page)

        composer = page.query_selector(_SEL_COMPOSER)
        if not composer:
            raise WhatsAppWebError("Could not locate message composer to verify text before auto-send.")

        page.wait_for_timeout(500)

        sent = False
        try:
            send_btn = page.wait_for_selector(_SEL_SEND_BTN, timeout=_SEND_TIMEOUT_MS)
            if send_btn:
                send_btn.click()
                sent = True
                LOGGER.info("Auto-sent via send button click for +%s", phone)
        except Exception as exc:
            LOGGER.debug("Send button not found (%s), falling back to Enter key.", exc)

        if not sent:
            try:
                composer = page.query_selector(_SEL_COMPOSER)
                if composer:
                    composer.click()
                    page.keyboard.press("Enter")
                    sent = True
                    LOGGER.info("Auto-sent via Enter key for +%s", phone)
            except Exception as exc:
                raise WhatsAppWebError(
                    f"Could not auto-send message for +{phone}: {exc}"
                ) from exc

        if not sent:
            raise WhatsAppWebError(
                f"Auto-send failed for +{phone}: neither send button click nor Enter key worked."
            )

        page.wait_for_timeout(400)
    except Exception as exc:
        if is_user_closed_error(exc):
            raise WhatsAppWebError("The browser tab was closed before the operation could finish.") from exc
        raise

    LOGGER.info("WhatsApp message auto-sent in %.2fs", time.perf_counter() - t0)

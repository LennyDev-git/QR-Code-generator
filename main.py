#!/usr/bin/env python3
"""
main.py

A polished QR Code Generator using Tkinter + ttk (English UI).
Features:
 - Responsive UI (QR generation runs in a background thread)
 - Live preview (PIL -> ImageTk)
 - Foreground/background color pickers
 - Error correction, box size, border config
 - Optional logo embedding with automatic scaling and subtle rounded white backing
 - Save (PNG) and open in system image viewer
 - Optional local HTTP tracker that produces a trackable URL:
     http://<local_ip>:<port>/track/<id>
   The tracker counts scans and exposes /stats/<id> returning JSON {"count": N}.
 - Minimal dependencies: pip install qrcode[pil] pillow

Author: adapted from original by Lenny
"""

from __future__ import annotations
import os
import sys
import tempfile
import threading
import queue
import platform
import logging
import uuid
import json
import socket
import socketserver
import urllib.request
from dataclasses import dataclass
from io import BytesIO
from typing import Optional, Dict

import tkinter as tk
from tkinter import ttk, colorchooser, filedialog, messagebox
from PIL import Image, ImageTk, ImageDraw
import qrcode
from qrcode.constants import ERROR_CORRECT_L, ERROR_CORRECT_M, ERROR_CORRECT_Q, ERROR_CORRECT_H
from http.server import BaseHTTPRequestHandler, HTTPServer

# ----------------------
# Logging
# ----------------------
logging.basicConfig(level=logging.INFO, format="[%(levelname)s] %(message)s")
logger = logging.getLogger("proqr_en")

# ----------------------
# Data classes
# ----------------------
@dataclass
class QROptions:
    data: str
    version: Optional[int] = None
    error_correction: int = ERROR_CORRECT_M
    box_size: int = 10
    border: int = 4
    fill_color: str = "#000000"
    back_color: str = "#ffffff"
    logo_path: Optional[str] = None
    logo_ratio: float = 0.20  # fraction of QR width


# ----------------------
# Background worker that generates QR images
# ----------------------
class QRWorker(threading.Thread):
    def __init__(self, opts: QROptions, result_queue: queue.Queue):
        super().__init__(daemon=True)
        self.opts = opts
        self.result_queue = result_queue

    def run(self):
        try:
            logger.info("Worker: generating QR image")
            img = self._create_qr_image(self.opts)
            bio = BytesIO()
            img.save(bio, format="PNG")
            png_bytes = bio.getvalue()
            self.result_queue.put(("ok", img, png_bytes))
            logger.info("Worker: finished")
        except Exception as e:
            logger.exception("Worker error")
            self.result_queue.put(("error", str(e)))

    @staticmethod
    def _create_qr_image(opts: QROptions) -> Image.Image:
        qr = qrcode.QRCode(
            version=opts.version or None,
            error_correction=opts.error_correction,
            box_size=opts.box_size,
            border=opts.border,
        )
        qr.add_data(opts.data)
        qr.make(fit=True)
        pil_img = qr.make_image(fill_color=opts.fill_color, back_color=opts.back_color).convert("RGBA")

        # embed logo if provided
        if opts.logo_path and os.path.exists(opts.logo_path):
            try:
                logo = Image.open(opts.logo_path).convert("RGBA")
                qr_w, qr_h = pil_img.size
                max_logo_w = int(qr_w * opts.logo_ratio)
                logo.thumbnail((max_logo_w, max_logo_w), Image.LANCZOS)

                lx, ly = logo.size
                xpos = (qr_w - lx) // 2
                ypos = (qr_h - ly) // 2

                # rounded white background for logo
                pad = max(8, int(min(lx, ly) * 0.12))
                bg_w, bg_h = lx + pad, ly + pad
                mask = Image.new("L", (bg_w, bg_h), 0)
                draw = ImageDraw.Draw(mask)
                radius = max(6, int(min(lx, ly) * 0.15))
                draw.rounded_rectangle((0, 0, bg_w, bg_h), radius=radius, fill=255)
                white = Image.new("RGBA", (bg_w, bg_h), (255, 255, 255, 230))

                pil_img.paste(white, (xpos - pad // 2, ypos - pad // 2), mask)
                pil_img.paste(logo, (xpos, ypos), logo)
            except Exception:
                logger.exception("Logo embedding failed - continuing without logo")
        return pil_img


# ----------------------
# Local tracker: small HTTP server counting hits
# ----------------------
class ThreadingHTTPServer(socketserver.ThreadingMixIn, HTTPServer):
    daemon_threads = True


def get_local_ip() -> str:
    """Return an outbound-local IP address (best-effort)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        # doesn't actually send data - used to discover the preferred outbound interface
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
    except Exception:
        ip = "127.0.0.1"
    finally:
        s.close()
    return ip


class TrackerServer:
    """
    Manages an ephemeral HTTP server that handles:
      - GET /track/<id>  -> increments counter and optionally redirects
      - GET /stats/<id>  -> returns JSON {"count": N}
    Counters are persisted in a small JSON file in the system temp directory.
    """
    def __init__(self):
        self._counters: Dict[str, int] = {}
        self._redirects: Dict[str, str] = {}
        self._lock = threading.Lock()
        self._server: Optional[ThreadingHTTPServer] = None
        self._server_thread: Optional[threading.Thread] = None
        self._storage_path = os.path.join(tempfile.gettempdir(), "proqr_tracker_counts.json")
        self._load_storage()

    def _load_storage(self):
        try:
            if os.path.exists(self._storage_path):
                with open(self._storage_path, "r", encoding="utf-8") as fh:
                    data = json.load(fh)
                    if isinstance(data, dict):
                        self._counters.update({k: int(v) for k, v in data.items()})
        except Exception:
            logger.exception("Failed to load tracker storage")

    def _save_storage(self):
        try:
            tmp = self._storage_path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(self._counters, fh)
            os.replace(tmp, self._storage_path)
        except Exception:
            logger.exception("Failed to save tracker storage")

    def start(self, host: str = "", port: int = 0):
        """Start the HTTP server on given host and port (use port=0 for ephemeral port)."""
        if self._server_thread and self._server_thread.is_alive():
            return

        handler_cls = self._make_handler()
        server = ThreadingHTTPServer((host, port), handler_cls)
        self._server = server

        def run_server():
            try:
                logger.info("Tracker server serving on %s:%s", *server.server_address)
                server.serve_forever()
            except Exception:
                logger.exception("Tracker server stopped")

        t = threading.Thread(target=run_server, daemon=True)
        self._server_thread = t
        t.start()

    def stop(self):
        if self._server:
            try:
                self._server.shutdown()
                self._server.server_close()
            except Exception:
                logger.exception("Error shutting down server")
            finally:
                self._server = None

    def get_port(self) -> Optional[int]:
        if self._server:
            return self._server.server_address[1]
        return None

    def register_track_id(self, tid: str, redirect_to: Optional[str] = None):
        with self._lock:
            if tid not in self._counters:
                self._counters[tid] = 0
            if redirect_to:
                self._redirects[tid] = redirect_to
            self._save_storage()

    def get_count(self, tid: str) -> int:
        with self._lock:
            return int(self._counters.get(tid, 0))

    def _make_handler(self):
        counters = self._counters
        redirects = self._redirects
        lock = self._lock
        save_fn = self._save_storage

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                # suppress default logging
                logger.debug("HTTP: " + format, *args)

            def do_GET(self):
                path = self.path
                # parse path components
                parts = path.strip("/").split("/")
                if len(parts) >= 2 and parts[0] == "track":
                    tid = parts[1]
                    with lock:
                        counters[tid] = counters.get(tid, 0) + 1
                        save_fn()
                        count = counters[tid]
                    redirect_to = redirects.get(tid)
                    if redirect_to:
                        # redirect caller (302)
                        self.send_response(302)
                        self.send_header("Location", redirect_to)
                        self.end_headers()
                    else:
                        # simple thank-you page
                        self.send_response(200)
                        self.send_header("Content-type", "text/html; charset=utf-8")
                        self.end_headers()
                        page = (
                            f"<html><head><meta charset='utf-8'><title>Thank you</title></head>"
                            f"<body style='font-family: sans-serif; text-align:center; padding:40px;'>"
                            f"<h1>Thanks — QR scanned!</h1>"
                            f"<p>Scans: <strong>{count}</strong></p>"
                            f"</body></html>"
                        )
                        self.wfile.write(page.encode("utf-8"))
                elif len(parts) >= 2 and parts[0] == "stats":
                    tid = parts[1]
                    with lock:
                        count = counters.get(tid, 0)
                    resp = json.dumps({"count": int(count)}).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-type", "application/json")
                    self.send_header("Content-Length", str(len(resp)))
                    self.end_headers()
                    self.wfile.write(resp)
                else:
                    # not found
                    self.send_response(404)
                    self.end_headers()

        return Handler


# ----------------------
# Main application GUI
# ----------------------
class ProQRApp(tk.Tk):
    POLL_INTERVAL_MS = 1200

    def __init__(self):
        super().__init__()
        self.title("Pro QR Code Generator — Tracker (English)")
        self.geometry("1000x680")
        self.minsize(900, 580)

        self._queue = queue.Queue()
        self._current_png: Optional[bytes] = None
        self._temp_preview_path: Optional[str] = None

        # tracker
        self.tracker = TrackerServer()
        self.tracker_running = False
        self.track_id: Optional[str] = None
        self.track_poll_after_id: Optional[str] = None

        self._build_ui()
        self.after(120, self._poll_queue)

    def _build_ui(self):
        style = ttk.Style(self)
        style.configure("Title.TLabel", font=(None, 16, "bold"))
        style.configure("Small.TLabel", font=(None, 10))

        # top toolbar
        toolbar = ttk.Frame(self, padding=(10, 8))
        toolbar.pack(side="top", fill="x")
        ttk.Label(toolbar, text="Pro QR Generator", style="Title.TLabel").pack(side="left")
        ttk.Label(toolbar, text=" • clean UI • local scan counter", style="Small.TLabel").pack(side="left", padx=8)

        container = ttk.Frame(self, padding=10)
        container.pack(fill="both", expand=True)

        # left panel (controls)
        left = ttk.Frame(container)
        left.pack(side="left", fill="y", padx=(0, 12))
        left.config(width=380)

        ttk.Label(left, text="Text / URL:").pack(anchor="w")
        self.data_text = tk.Text(left, height=6, width=44, wrap="word")
        self.data_text.pack(pady=(2, 8))

        opts_frame = ttk.LabelFrame(left, text="Options", padding=8)
        opts_frame.pack(fill="x", pady=6)

        ttk.Label(opts_frame, text="Error correction:").grid(row=0, column=0, sticky="w")
        self.ec_var = tk.StringVar(value="M")
        ec_combo = ttk.Combobox(opts_frame, textvariable=self.ec_var, state="readonly", width=12)
        ec_combo['values'] = ("L (7%)", "M (15%)", "Q (25%)", "H (30%)")
        ec_combo.current(1)
        ec_combo.grid(row=0, column=1, padx=6)

        ttk.Label(opts_frame, text="Box size:").grid(row=1, column=0, sticky="w")
        self.box_var = tk.IntVar(value=10)
        ttk.Spinbox(opts_frame, from_=1, to=40, textvariable=self.box_var, width=8).grid(row=1, column=1, padx=6)

        ttk.Label(opts_frame, text="Border:").grid(row=2, column=0, sticky="w")
        self.border_var = tk.IntVar(value=4)
        ttk.Spinbox(opts_frame, from_=1, to=20, textvariable=self.border_var, width=8).grid(row=2, column=1, padx=6)

        # colors and logo
        colors_frame = ttk.Frame(left)
        colors_frame.pack(fill="x", pady=(8, 4))
        ttk.Label(colors_frame, text="Foreground:").grid(row=0, column=0, sticky="w")
        self.fill_color = "#000000"
        self.fill_btn = ttk.Button(colors_frame, text=self.fill_color, command=self._choose_fill, width=12)
        self.fill_btn.grid(row=0, column=1, padx=6)

        ttk.Label(colors_frame, text="Background:").grid(row=1, column=0, sticky="w")
        self.back_color = "#ffffff"
        self.back_btn = ttk.Button(colors_frame, text=self.back_color, command=self._choose_back, width=12)
        self.back_btn.grid(row=1, column=1, padx=6)

        logo_frame = ttk.Frame(left)
        logo_frame.pack(fill="x", pady=(6, 4))
        ttk.Label(logo_frame, text="Logo (optional):").grid(row=0, column=0, sticky="w")
        self.logo_label = ttk.Label(logo_frame, text="No file", width=26, foreground="#666")
        self.logo_label.grid(row=0, column=1, padx=6)
        ttk.Button(logo_frame, text="Browse", command=self._choose_logo).grid(row=0, column=2)

        ttk.Label(logo_frame, text="Logo size (%):").grid(row=1, column=0, sticky="w", pady=(6,0))
        self.logo_scale_var = tk.IntVar(value=20)
        ttk.Scale(logo_frame, from_=5, to=40, variable=self.logo_scale_var, orient="horizontal").grid(row=1, column=1, columnspan=2, sticky="ew", padx=6)

        # action buttons
        actions = ttk.Frame(left)
        actions.pack(fill="x", pady=(10, 6))
        self.generate_btn = ttk.Button(actions, text="Generate", command=self._on_generate)
        self.generate_btn.pack(side="left")
        self.save_btn = ttk.Button(actions, text="Save PNG", command=self._on_save, state="disabled")
        self.save_btn.pack(side="left", padx=6)
        self.open_btn = ttk.Button(actions, text="Open", command=self._on_open, state="disabled")
        self.open_btn.pack(side="left", padx=6)
        self.copy_path_btn = ttk.Button(actions, text="Copy path", command=self._on_copy_path, state="disabled")
        self.copy_path_btn.pack(side="left", padx=6)

        self.auto_open_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(left, text="Auto-open after generate", variable=self.auto_open_var).pack(anchor="w", pady=(6,0))

        # tracker frame
        tracker_frame = ttk.LabelFrame(left, text="Local Scan Counter (optional)", padding=8)
        tracker_frame.pack(fill="x", pady=(10, 4))

        self.tracker_enable_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(tracker_frame, text="Enable tracker (local HTTP server)", variable=self.tracker_enable_var, command=self._toggle_tracker).grid(row=0, column=0, columnspan=2, sticky="w")

        ttk.Label(tracker_frame, text="Redirect URL (optional):").grid(row=1, column=0, sticky="w", pady=(6,0))
        self.redirect_entry = ttk.Entry(tracker_frame, width=30)
        self.redirect_entry.grid(row=1, column=1, sticky="ew", padx=6, pady=(6,0))

        ttk.Button(tracker_frame, text="Copy Track URL", command=self._copy_track_url).grid(row=2, column=0, pady=(8,0))
        self.track_url_label = ttk.Label(tracker_frame, text="No track URL", wraplength=260, foreground="#006")
        self.track_url_label.grid(row=2, column=1, sticky="w", padx=6)

        ttk.Label(tracker_frame, text="Live scans:").grid(row=3, column=0, sticky="w", pady=(8,0))
        self.scan_count_var = tk.IntVar(value=0)
        ttk.Label(tracker_frame, textvariable=self.scan_count_var, font=(None, 12, "bold")).grid(row=3, column=1, sticky="w", padx=6, pady=(8,0))

        # status line
        self.status_var = tk.StringVar(value="Ready")
        ttk.Label(left, textvariable=self.status_var, foreground="#006", wraplength=320).pack(pady=(8,0))

        # right panel (preview)
        right = ttk.Frame(container)
        right.pack(side="left", fill="both", expand=True)

        ttk.Label(right, text="Live Preview", font=(None, 12, "bold")).pack(anchor="nw")
        preview_border = ttk.Frame(right, relief="solid", borderwidth=1)
        preview_border.pack(fill="both", expand=True, padx=6, pady=6)
        self.preview_label = ttk.Label(preview_border, background="#fff", anchor="center")
        self.preview_label.pack(fill="both", expand=True, padx=12, pady=12)

        # footer
        footer = ttk.Frame(self, padding=(8,4))
        footer.pack(side="bottom", fill="x")
        ttk.Button(footer, text="Copy image path", command=self._copy_image_path_to_clipboard).pack(side="right")

    # ----------------------
    # UI helpers
    # ----------------------
    def _set_status(self, text: str):
        self.status_var.set(text)
        logger.info(text)

    def _choose_fill(self):
        col = colorchooser.askcolor(color=self.fill_color, parent=self)
        if col and col[1]:
            self.fill_color = col[1]
            self.fill_btn.config(text=self.fill_color)

    def _choose_back(self):
        col = colorchooser.askcolor(color=self.back_color, parent=self)
        if col and col[1]:
            self.back_color = col[1]
            self.back_btn.config(text=self.back_color)

    def _choose_logo(self):
        path = filedialog.askopenfilename(title="Select logo", filetypes=[("Image files", "*.png;*.jpg;*.jpeg;*.gif;*.bmp")])
        if path:
            self.logo_label.config(text=os.path.basename(path))
            self._logo_path = path
        else:
            self._logo_path = None
            self.logo_label.config(text="No file")

    def _get_error_correction(self):
        mapping = {"L": ERROR_CORRECT_L, "M": ERROR_CORRECT_M, "Q": ERROR_CORRECT_Q, "H": ERROR_CORRECT_H}
        val = self.ec_var.get()
        key = val.strip()[0] if val else "M"
        return mapping.get(key, ERROR_CORRECT_M)

    # ----------------------
    # Generate / Polling
    # ----------------------
    def _on_generate(self):
        raw_text = self.data_text.get("1.0", "end").strip()
        if not raw_text and not self.tracker_enable_var.get():
            messagebox.showwarning("Missing data", "Please enter text or URL to encode, or enable the tracker to generate a track URL.")
            return

        if self.tracker_enable_var.get():
            if not self.track_id:
                self.track_id = uuid.uuid4().hex
            if not self.tracker_running:
                self._start_tracker()
            port = self.tracker.get_port()
            if port is None:
                messagebox.showerror("Tracker error", "Local tracker is not available.")
                return
            local_ip = get_local_ip()
            track_url = f"http://{local_ip}:{port}/track/{self.track_id}"
            redirect_to = self.redirect_entry.get().strip() or None
            self.tracker.register_track_id(self.track_id, redirect_to=redirect_to)
            text_to_encode = track_url
            self.track_url_label.config(text=track_url)
        else:
            text_to_encode = raw_text

        opts = QROptions(
            data=text_to_encode,
            version=None,
            error_correction=self._get_error_correction(),
            box_size=int(self.box_var.get()),
            border=int(self.border_var.get()),
            fill_color=self.fill_color,
            back_color=self.back_color,
            logo_path=getattr(self, "_logo_path", None),
            logo_ratio=float(self.logo_scale_var.get()) / 100.0,
        )

        # disable UI while generating
        self.generate_btn.config(state="disabled")
        self.save_btn.config(state="disabled")
        self.open_btn.config(state="disabled")
        self.copy_path_btn.config(state="disabled")
        self._set_status("Generating...")

        worker = QRWorker(opts, self._queue)
        worker.start()

        if self.tracker_enable_var.get():
            self._start_polling_stats()

    def _poll_queue(self):
        try:
            item = self._queue.get_nowait()
        except queue.Empty:
            self.after(120, self._poll_queue)
            return

        tag = item[0]
        if tag == "ok":
            _, pil_img, png_bytes = item
            self._current_png = png_bytes
            self._show_preview(pil_img)
            self._set_status("Generated")
            self.generate_btn.config(state="normal")
            self.save_btn.config(state="normal")
            self.copy_path_btn.config(state="normal")

            if self.auto_open_var.get():
                fd, path = tempfile.mkstemp(suffix=".png", prefix="proqr_")
                os.close(fd)
                with open(path, "wb") as fh:
                    fh.write(png_bytes)
                self._temp_preview_path = path
                self.open_btn.config(state="normal")
                self._open_path(path)

        elif tag == "error":
            _, err = item
            messagebox.showerror("Generation error", f"An error occurred while generating the QR code:\n\n{err}")
            self._set_status("Error")
            self.generate_btn.config(state="normal")

        self.after(120, self._poll_queue)

    def _show_preview(self, pil_img: Image.Image):
        w = max(240, self.preview_label.winfo_width() or 480)
        h = max(240, self.preview_label.winfo_height() or 480)
        max_side = min(max(w, h), 1600)
        img = pil_img.copy()
        img.thumbnail((max_side, max_side), Image.LANCZOS)
        thumb = Image.new("RGBA", img.size, (255, 255, 255, 255))
        thumb.paste(img, (0, 0), img)
        self._preview_tk = ImageTk.PhotoImage(thumb)
        self.preview_label.config(image=self._preview_tk)

    # ----------------------
    # Save / Open / Copy
    # ----------------------
    def _on_save(self):
        if not self._current_png:
            return
        path = filedialog.asksaveasfilename(defaultextension=".png", filetypes=[("PNG Files", "*.png")])
        if not path:
            return
        try:
            with open(path, "wb") as fh:
                fh.write(self._current_png)
            self._temp_preview_path = path
            self.open_btn.config(state="normal")
            self._set_status(f"Saved: {path}")
            messagebox.showinfo("Saved", f"Saved to:\n{path}")
        except Exception:
            logger.exception("Save failed")
            messagebox.showerror("Save error", "Could not save file.")

    def _on_open(self):
        if not self._temp_preview_path or not os.path.exists(self._temp_preview_path):
            messagebox.showinfo("No file", "No generated file available. Use Save or Auto-open.")
            return
        self._open_path(self._temp_preview_path)

    def _on_copy_path(self):
        if not self._temp_preview_path:
            if not self._current_png:
                return
            fd, path = tempfile.mkstemp(suffix=".png", prefix="proqr_")
            os.close(fd)
            with open(path, "wb") as fh:
                fh.write(self._current_png)
            self._temp_preview_path = path
        try:
            self.clipboard_clear()
            self.clipboard_append(self._temp_preview_path)
            self._set_status("Copied file path to clipboard")
            messagebox.showinfo("Copied", "Path to generated PNG copied to clipboard.")
        except Exception:
            logger.exception("Clipboard copy failed")
            messagebox.showwarning("Copy failed", "Could not copy to clipboard.")

    def _copy_image_path_to_clipboard(self):
        if self._temp_preview_path and os.path.exists(self._temp_preview_path):
            try:
                self.clipboard_clear()
                self.clipboard_append(self._temp_preview_path)
                messagebox.showinfo("Copied", "Image path copied to clipboard.")
            except Exception:
                logger.exception("Copy failed")
                messagebox.showwarning("Copy failed", "Could not copy to clipboard.")
        else:
            messagebox.showinfo("No file", "No saved image available yet.")

    def _copy_track_url(self):
        if not self.track_id:
            messagebox.showinfo("No Track URL", "Tracker not initialized. Generate with tracker enabled.")
            return
        port = self.tracker.get_port()
        if port is None:
            messagebox.showwarning("Tracker not running", "The tracker is not running.")
            return
        local_ip = get_local_ip()
        url = f"http://{local_ip}:{port}/track/{self.track_id}"
        try:
            self.clipboard_clear()
            self.clipboard_append(url)
            messagebox.showinfo("Copied", "Track URL copied to clipboard.")
        except Exception:
            logger.exception("Copy failed")
            messagebox.showwarning("Copy failed", "Could not copy to clipboard.")

    @staticmethod
    def _open_path(path: str):
        try:
            sys_plat = platform.system().lower()
            if sys_plat == "windows":
                os.startfile(path)  # type: ignore
            elif sys_plat == "darwin":
                import subprocess
                subprocess.run(["open", path], check=False)
            else:
                import subprocess
                subprocess.run(["xdg-open", path], check=False)
        except Exception:
            logger.exception("Open failed")
            messagebox.showwarning("Open failed", "Could not open this file with system viewer.")

    # ----------------------
    # Tracker controls and polling
    # ----------------------
    def _toggle_tracker(self):
        if self.tracker_enable_var.get():
            self._start_tracker()
        else:
            self._stop_tracker()

    def _start_tracker(self):
        if not self.tracker_running:
            self.tracker.start(host="", port=0)
            # wait briefly for server to bind
            for _ in range(30):
                port = self.tracker.get_port()
                if port:
                    break
                threading.Event().wait(0.05)
            port = self.tracker.get_port()
            if not port:
                messagebox.showerror("Tracker error", "Unable to start local tracker.")
                return
            self.tracker_running = True
            self._set_status(f"Tracker running on port {port}")
            self.track_id = uuid.uuid4().hex
            redirect = self.redirect_entry.get().strip() or None
            self.tracker.register_track_id(self.track_id, redirect_to=redirect)
            local_ip = get_local_ip()
            self.track_url_label.config(text=f"http://{local_ip}:{port}/track/{self.track_id}")
            self._start_polling_stats()

    def _stop_tracker(self):
        if self.tracker_running:
            self.tracker.stop()
            self.tracker_running = False
            self.track_id = None
            self.track_url_label.config(text="No track URL")
            self.scan_count_var.set(0)
            if self.track_poll_after_id:
                try:
                    self.after_cancel(self.track_poll_after_id)
                except Exception:
                    pass
                self.track_poll_after_id = None
            self._set_status("Tracker stopped")

    def _start_polling_stats(self):
        if not self.tracker_running or not self.track_id:
            return
        port = self.tracker.get_port()
        if port is None:
            return
        local_host = "127.0.0.1"
        url = f"http://{local_host}:{port}/stats/{self.track_id}"

        def poll():
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "ProQRGenerator/1.0"})
                with urllib.request.urlopen(req, timeout=1.2) as resp:
                    data = resp.read()
                    obj = json.loads(data.decode("utf-8"))
                    count = int(obj.get("count", 0))
                    self.scan_count_var.set(count)
            except Exception:
                logger.debug("Stats poll failed (server may not be ready)")
            finally:
                self.track_poll_after_id = self.after(self.POLL_INTERVAL_MS, poll)

        if self.track_poll_after_id:
            try:
                self.after_cancel(self.track_poll_after_id)
            except Exception:
                pass
            self.track_poll_after_id = None
        poll()


# ----------------------
# Entrypoint
# ----------------------
def main():
    try:
        _ = Image  # ensure PIL is importable
    except Exception:
        print("Missing dependency: pillow. Install via: pip install pillow")
        raise

    app = ProQRApp()
    app.mainloop()


if __name__ == "__main__":
    main()

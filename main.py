#!/usr/bin/env python3
"""
tk_pro_qr_generator.py

A professional, production-ready QR Code Generator using Tkinter + ttk.
Features:
 - Responsive UI (generation runs in a background thread)
 - Live preview (PIL -> ImageTk)
 - Color pickers for foreground/background
 - Error correction, box size, border config
 - Optional logo embedding with automatic scaling and subtle rounded white backing
 - Save (PNG), Auto-open in system image viewer
 - Minimal logging and robust error handling

Dependencies:
    pip install qrcode[pil] pillow

Run:
    python tk_pro_qr_generator.py

Author: Lenny
"""

from __future__ import annotations
import os
import sys
import tempfile
import threading
import queue
import platform
import logging
from dataclasses import dataclass
from io import BytesIO
from typing import Optional

import tkinter as tk
from tkinter import ttk, colorchooser, filedialog, messagebox
from PIL import Image, ImageTk, ImageOps, ImageDraw
import qrcode
from qrcode.constants import ERROR_CORRECT_L, ERROR_CORRECT_M, ERROR_CORRECT_Q, ERROR_CORRECT_H

# ----------------------
# Logging
# ----------------------
logging.basicConfig(level=logging.INFO, format="[%(levelname)s] %(message)s")
logger = logging.getLogger("tkproqr")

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
# Worker: runs in background thread
# ----------------------
class QRWorker(threading.Thread):
    """Background worker that generates a QR PIL image and returns result via a queue."""

    def __init__(self, opts: QROptions, result_queue: queue.Queue):
        super().__init__(daemon=True)
        self.opts = opts
        self.result_queue = result_queue

    def run(self):
        try:
            logger.info("Worker: start generating QR")
            img = self._create_qr_image(self.opts)
            # return bytes and PIL image
            bio = BytesIO()
            img.save(bio, format="PNG")
            png_bytes = bio.getvalue()
            self.result_queue.put(("ok", img, png_bytes))
            logger.info("Worker: finished")
        except Exception as e:
            logger.exception("Worker: error during generation")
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

        # embed logo if requested
        if opts.logo_path and os.path.exists(opts.logo_path):
            logo = Image.open(opts.logo_path).convert("RGBA")
            qr_w, qr_h = pil_img.size
            max_logo_w = int(qr_w * opts.logo_ratio)
            logo.thumbnail((max_logo_w, max_logo_w), Image.LANCZOS)

            lx, ly = logo.size
            xpos = (qr_w - lx) // 2
            ypos = (qr_h - ly) // 2

            # create rounded white background for logo (subtle)
            pad = max(8, int(min(lx, ly) * 0.12))
            bg_w, bg_h = lx + pad, ly + pad
            background = Image.new("RGBA", (bg_w, bg_h), (255, 255, 255, 0))
            mask = Image.new("L", (bg_w, bg_h), 0)
            draw = ImageDraw.Draw(mask)
            radius = max(6, int(min(lx, ly) * 0.15))
            draw.rounded_rectangle((0, 0, bg_w, bg_h), radius=radius, fill=255)
            white = Image.new("RGBA", (bg_w, bg_h), (255, 255, 255, 230))

            # paste white rounded background then logo
            pil_img.paste(white, (xpos - pad // 2, ypos - pad // 2), mask)
            pil_img.paste(logo, (xpos, ypos), logo)

        return pil_img


# ----------------------
# Main Application
# ----------------------
class ProQRApp(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Pro QR Code Generator")
        self.geometry("980x640")
        self.minsize(800, 560)

        # result queue for worker
        self._q = queue.Queue()
        self._current_png: Optional[bytes] = None
        self._temp_preview_path: Optional[str] = None

        self._build_ui()
        # poll queue
        self.after(100, self._poll_queue)

    def _build_ui(self):
        # use ttk styles
        style = ttk.Style()
        # default theme normally OK; user can change

        container = ttk.Frame(self, padding=10)
        container.pack(fill="both", expand=True)

        # left controls
        left = ttk.Frame(container)
        left.pack(side="left", fill="y", padx=(0, 12))
        left.config(width=360)

        title = ttk.Label(left, text="Professional QR Code Generator", font=(None, 16, "bold"))
        title.pack(pady=(0, 12))

        ttk.Label(left, text="Text / URL:").pack(anchor="w")
        self.data_txt = tk.Text(left, height=6, width=45, wrap="word")
        self.data_txt.pack(pady=(2, 8))

        opts_frame = ttk.Frame(left)
        opts_frame.pack(fill="x", pady=6)

        ttk.Label(opts_frame, text="Error correction:").grid(row=0, column=0, sticky="w")
        self.ec_var = tk.StringVar(value="M")
        ec_combo = ttk.Combobox(opts_frame, textvariable=self.ec_var, state="readonly", width=10)
        ec_combo['values'] = ("L (7%)", "M (15%)", "Q (25%)", "H (30%)")
        ec_combo.current(1)
        ec_combo.grid(row=0, column=1, sticky="ew", padx=6)

        ttk.Label(opts_frame, text="Box size:").grid(row=1, column=0, sticky="w")
        self.box_var = tk.IntVar(value=10)
        box_spin = ttk.Spinbox(opts_frame, from_=1, to=40, textvariable=self.box_var, width=8)
        box_spin.grid(row=1, column=1, sticky="w", padx=6)

        ttk.Label(opts_frame, text="Border:").grid(row=2, column=0, sticky="w")
        self.border_var = tk.IntVar(value=4)
        border_spin = ttk.Spinbox(opts_frame, from_=1, to=10, textvariable=self.border_var, width=8)
        border_spin.grid(row=2, column=1, sticky="w", padx=6)

        # color pickers
        colors_frame = ttk.Frame(left)
        colors_frame.pack(fill="x", pady=(8, 6))
        ttk.Label(colors_frame, text="Fill color:").grid(row=0, column=0, sticky="w")
        self.fill_color = "#000000"
        self.fill_btn = ttk.Button(colors_frame, text="Choose", command=self._choose_fill)
        self.fill_btn.grid(row=0, column=1, sticky="w", padx=6)

        ttk.Label(colors_frame, text="Back color:").grid(row=1, column=0, sticky="w")
        self.back_color = "#ffffff"
        self.back_btn = ttk.Button(colors_frame, text="Choose", command=self._choose_back)
        self.back_btn.grid(row=1, column=1, sticky="w", padx=6)

        # logo
        logo_frame = ttk.Frame(left)
        logo_frame.pack(fill="x", pady=(8, 6))
        ttk.Label(logo_frame, text="Logo (optional):").grid(row=0, column=0, sticky="w")
        self.logo_label = ttk.Label(logo_frame, text="No file selected", width=28, foreground="#666")
        self.logo_label.grid(row=0, column=1, padx=6)
        ttk.Button(logo_frame, text="Browse", command=self._choose_logo).grid(row=0, column=2)

        ttk.Label(logo_frame, text="Logo scale:").grid(row=1, column=0, sticky="w", pady=(6,0))
        self.logo_scale_var = tk.IntVar(value=20)
        logo_scale = ttk.Scale(logo_frame, from_=5, to=40, variable=self.logo_scale_var, orient="horizontal")
        logo_scale.grid(row=1, column=1, columnspan=2, sticky="ew", padx=6)

        # action buttons
        btns = ttk.Frame(left)
        btns.pack(fill="x", pady=(10, 4))

        self.generate_btn = ttk.Button(btns, text="Generate", command=self._on_generate)
        self.generate_btn.pack(side="left")

        self.save_btn = ttk.Button(btns, text="Save", command=self._on_save, state="disabled")
        self.save_btn.pack(side="left", padx=6)

        self.open_btn = ttk.Button(btns, text="Open (System)", command=self._on_open, state="disabled")
        self.open_btn.pack(side="left", padx=6)

        self.copy_btn = ttk.Button(btns, text="Copy path", command=self._on_copy_path, state="disabled")
        self.copy_btn.pack(side="left", padx=6)

        self.auto_open_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(left, text="Auto-open after generate", variable=self.auto_open_var).pack(anchor="w", pady=(6,0))

        # status
        self.status_var = tk.StringVar(value="Ready")
        ttk.Label(left, textvariable=self.status_var, foreground="#006", wraplength=320).pack(pady=(8,0))

        # right preview
        right = ttk.Frame(container)
        right.pack(side="left", fill="both", expand=True)

        ttk.Label(right, text="Live Preview", font=(None, 12, "bold")).pack(anchor="nw")
        self.preview_label = ttk.Label(right, background="#fff", anchor="center")
        self.preview_label.pack(fill="both", expand=True, padx=6, pady=6)
        self.preview_label.config(borderwidth=1, relief="solid")

    # ----------------------
    # UI actions
    # ----------------------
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
            self.logo_label.config(text="No file selected")

    def _set_status(self, txt: str):
        self.status_var.set(txt)
        logger.info(txt)

    def _get_error_correction(self):
        idx = {"L": ERROR_CORRECT_L, "M": ERROR_CORRECT_M, "Q": ERROR_CORRECT_Q, "H": ERROR_CORRECT_H}
        # combobox value like 'M (15%)' or 'M'
        val = self.ec_var.get()
        # accept either "M (15%)" or just first char
        key = val.strip()[0] if val else "M"
        return idx.get(key, ERROR_CORRECT_M)

    def _on_generate(self):
        data = self.data_txt.get("1.0", "end").strip()
        if not data:
            messagebox.showwarning("Missing data", "Please enter text or URL to encode.")
            return

        opts = QROptions(
            data=data,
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
        self.copy_btn.config(state="disabled")
        self._set_status("Generating...")

        worker = QRWorker(opts, self._q)
        worker.start()

    def _poll_queue(self):
        try:
            item = self._q.get_nowait()
        except queue.Empty:
            self.after(100, self._poll_queue)
            return

        tag = item[0]
        if tag == "ok":
            _, pil_img, png_bytes = item
            self._current_png = png_bytes
            # render preview
            self._show_preview(pil_img)
            self._set_status("Generated")
            self.generate_btn.config(state="normal")
            self.save_btn.config(state="normal")
            self.copy_btn.config(state="normal")

            # auto-open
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

        self.after(100, self._poll_queue)

    def _show_preview(self, pil_img: Image.Image):
        # fit into preview label size while preserving ratio
        w = self.preview_label.winfo_width() or 480
        h = self.preview_label.winfo_height() or 480
        max_side = min(max(w, h), 1500)
        img = pil_img.copy()
        img.thumbnail((max_side, max_side), Image.LANCZOS)
        self._preview_tk = ImageTk.PhotoImage(img)
        self.preview_label.config(image=self._preview_tk)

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
        except Exception as e:
            logger.exception("Save failed")
            messagebox.showerror("Save error", f"Could not save file:\n{e}")

    def _on_open(self):
        if not self._temp_preview_path or not os.path.exists(self._temp_preview_path):
            messagebox.showinfo("No file", "No generated file available. Try Save or enable Auto-open.")
            return
        self._open_path(self._temp_preview_path)

    def _on_copy_path(self):
        # copy the path of last-saved/preview file to clipboard (useful to paste into other apps)
        if not self._temp_preview_path:
            # if not saved, write a temp file first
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

    @staticmethod
    def _open_path(path: str):
        try:
            sys_platform = platform.system().lower()
            if sys_platform == "windows":
                os.startfile(path)  # type: ignore
            elif sys_platform == "darwin":
                import subprocess
                subprocess.run(["open", path], check=False)
            else:
                import subprocess
                subprocess.run(["xdg-open", path], check=False)
        except Exception:
            logger.exception("Open path failed")
            messagebox.showwarning("Open failed", "Could not open the file with the system viewer.")


# ----------------------
# Entrypoint
# ----------------------
def main():
    # make sure pillow is available
    try:
        _ = Image
    except Exception as exc:
        print("Missing dependency: pillow. Install via: pip install pillow")
        raise

    app = ProQRApp()
    app.mainloop()


if __name__ == "__main__":
    main()

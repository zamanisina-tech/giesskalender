#!/usr/bin/env python3
"""Embedding helper: run CLIP (same code path as the app) in headless Chromium.
   texts(list[str]) -> np.ndarray, images(list[path]) -> np.ndarray"""
import pathlib, sys
import numpy as np
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from playwright.sync_api import sync_playwright
import serve

class Lab:
    def __enter__(self):
        self.srv = serve.start()
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"
        self.p = sync_playwright().start()
        self.b = self.p.chromium.launch()
        self.pg = self.b.new_page()
        self.pg.goto(self.base + "/tools/embed.html")
        self.pg.wait_for_function("window.ready === true")
        return self
    def texts(self, t):
        return np.array(self.pg.evaluate("t => window.embedTexts(t)", t), dtype=np.float32)
    def images(self, urls):
        return np.array(self.pg.evaluate("u => window.embedImages(u)", urls), dtype=np.float32)
    def __exit__(self, *a):
        self.b.close(); self.p.stop(); self.srv.shutdown()

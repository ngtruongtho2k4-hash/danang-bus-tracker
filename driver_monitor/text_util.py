"""Tiện ích chữ: OpenCV putText không vẽ được dấu tiếng Việt nên quy về chữ không dấu."""

import unicodedata


def ascii_vi(text: str) -> str:
    text = (text or "").replace("đ", "d").replace("Đ", "D")
    return "".join(c for c in unicodedata.normalize("NFD", text) if unicodedata.category(c) != "Mn")

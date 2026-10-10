"""Delivery subsystem: terminal, Markdown archive, and XMPP self-delivery."""

from .markdown import report_to_json, report_to_markdown, save_markdown
from .terminal import render_report

__all__ = ["render_report", "report_to_json", "report_to_markdown", "save_markdown"]

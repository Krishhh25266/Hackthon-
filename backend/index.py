"""Vercel entrypoint: exposes the FastAPI app."""

from app.main import app

__all__ = ["app"]

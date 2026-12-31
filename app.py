"""Entry point for Vercel. On your own computer use start.bat or start.sh."""
from fastapi import FastAPI

from journal.server import online_app

app: FastAPI = online_app()

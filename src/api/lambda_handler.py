"""Adaptador de AWS Lambda (Function URL) para FastAPI."""

from mangum import Mangum

from src.api.main import app

handler = Mangum(app, lifespan="off")

"""Central configuration loaded from the project's .env file."""

import os
from dotenv import load_dotenv

load_dotenv()

DISCORD_BOT_TOKEN = os.getenv("DISCORD_BOT_TOKEN", "").strip()
TICKETS_CHANNEL_ID = os.getenv("TICKETS_CHANNEL_ID", "").strip()
MONGODB_URI = os.getenv("MONGODB_URI", "mongodb://localhost:27017/").strip()
MONGODB_DATABASE = os.getenv("MONGODB_DATABASE", "dcbot").strip()

FRONTEND_ORIGINS = [
    origin.strip()
    for origin in os.getenv(
        "FRONTEND_ORIGINS",
        "http://localhost:5173, http://localhost:5174, http://localhost:5175"
    ).split(",")
    if origin.strip()
]

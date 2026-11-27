from pymongo import MongoClient

client = MongoClient(
    "mongodb://localhost:27017/",
    serverSelectionTimeoutMS=5000
)

db = client["dcbot"]

tickets = db["tickets"]
tickets.create_index("ticket_id", unique=True)
messages = db["messages"]

messages.create_index(
    "ticket_id",
    unique=True,
    partialFilterExpression={
        "ticket_id": {"$exists": True}
    }
)
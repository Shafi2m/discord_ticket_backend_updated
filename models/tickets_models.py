
from pydantic import BaseModel, Field


class TicketForm(BaseModel):
    email: str = Field(min_length=1, max_length=320)
    description: str = Field(min_length=1, max_length=4000)
    category: str = Field(min_length=1, max_length=100)

    # Attachments are handled separately as uploaded files.

from pydantic import BaseModel, Field

class TicketForm(BaseModel):
    description: str = Field(min_length=1, max_length=4000)
    category: str = Field(min_length=1, max_length=100)
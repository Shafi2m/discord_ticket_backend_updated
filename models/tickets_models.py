"""Request models for the ticket API."""

from pydantic import AliasChoices, BaseModel, ConfigDict, Field


class TicketForm(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    description: str = Field(
        min_length=1,
        max_length=4000,
        validation_alias=AliasChoices("description", "Description"),
    )
    category: str = Field(
        min_length=1,
        max_length=100,
        validation_alias=AliasChoices("category", "Category"),
    )

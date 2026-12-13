"""What goes IN and OUT of the API. Not the database models: we choose what is public."""

from datetime import date

from pydantic import BaseModel, ConfigDict, Field


class OrderOut(BaseModel):
    id: str
    status: str
    carrier: str | None
    eta: date | None
    delivered_on: date | None
    model_config = ConfigDict(from_attributes=True)


class ChatIn(BaseModel):
    # Optional: without it the customer's active conversation is used (see app/conversations.py)
    conversation_id: str | None = None
    customer_id: str = Field(min_length=1)
    message: str = Field(min_length=1, max_length=2000)


class ChatOut(BaseModel):
    answer: str


class NewConversationIn(BaseModel):
    customer_id: str = Field(min_length=1)


class SwitchConversationIn(BaseModel):
    customer_id: str = Field(min_length=1)
    conversation_id: str = Field(min_length=1)


class ReplyIn(BaseModel):
    text: str = Field(min_length=1, max_length=3000)


class DocumentIn(BaseModel):
    filename: str = Field(pattern=r"^[a-z0-9_-]+\.md$", max_length=100)
    content: str = Field(min_length=1, max_length=100_000)

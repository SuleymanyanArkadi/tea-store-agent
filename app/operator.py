"""How handoffs look in the operator's Telegram chat.

The operator chat can be (a) your private chat with the bot, or (b) a group with Topics turned
on. In a topic group every handoff gets its own topic, named "#82 tg-100": the operator answers
by just writing in the topic, and /close ends the conversation and closes the topic. The group
stays tidy however many customers ask for a human.
"""


def topic_title(handoff_id: int, customer_id: str) -> str:
    return f"#{handoff_id} {customer_id}"[:128]  # Telegram allows 128 characters


def finished_topic_title(handoff_id: int, customer_id: str) -> str:
    return f"\u2705 {topic_title(handoff_id, customer_id)}"[:128]

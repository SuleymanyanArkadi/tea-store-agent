"""How handoffs look in the operator's Telegram chat.

The operator chat can be (a) your private chat with the bot, or (b) a group with Topics turned
on. In a topic group every handoff gets its own topic, named "#82 tg-100": the operator answers
by just writing in the topic, and /close ends the conversation and closes the topic. The group
stays tidy however many customers ask for a human.
"""

import html

# Telegram's own topic icons (getForumTopicIconStickers): an open case burns, a closed one is
# ticked, so the list of topics can be scanned at a glance. Topics cannot be sorted by a bot:
# Telegram orders them by last activity (a customer's new message moves a topic to the top).
OPEN_TOPIC_ICON = "5312241539987020022"  # fire
CLOSED_TOPIC_ICON = "5237699328843200968"  # check mark

CLOSED_MESSAGE = "\u2705 Chat with our team is closed. I'm the assistant again: ask me anything."


def support_message(text: str, shop_name: str) -> str:
    """What the customer sees when a human answers: a bold header, then the text.

    Sent with parse_mode=HTML, so everything the operator typed is escaped: a "<b>" or an "&"
    in the answer is shown as typed and can never break the message.
    """
    return f"\U0001f4ac <b>{html.escape(shop_name)} support</b>\n\n{html.escape(text)}"


def topic_title(handoff_id: int, customer_id: str) -> str:
    return f"#{handoff_id} {customer_id}"[:128]  # Telegram allows 128 characters


def finished_topic_title(handoff_id: int, customer_id: str) -> str:
    return f"\u2705 {topic_title(handoff_id, customer_id)}"[:128]

"""Lesson 0: the first call to a language model.

YOUR TASK: fill in the three TODOs, then run:  uv run python lessons/lesson0_first_call.py

Hints are in the comments. Try the docs only after you have tried yourself.
"""

import os

from dotenv import load_dotenv
from anthropic import Anthropic

# TODO 1: import the Anthropic client class from the `anthropic` package.

load_dotenv()  # reads the .env file into environment variables


def main() -> None:
    # TODO 2: create a client. It finds ANTHROPIC_API_KEY in the environment by itself.
    client = Anthropic()

    # TODO 3: send ONE message ("Say hello to a tea shop customer in one sentence.")
    res = client.messages.create(
        model=os.environ["MODEL"],
        max_tokens=100,
        messages=[{"role": "user", "content": "Say hello to a tea shop customer in one sentence."}],
    )

    print("Answer:", res.content[0].text)
    print("Input tokens:", res.usage.input_tokens)
    print("Output tokens:", res.usage.output_tokens)
    print(res)
    # Hint: client.messages.create(model=..., max_tokens=..., messages=[{"role": ..., "content": ...}])
    # The model name is in os.environ["MODEL"].

    # Then print: the answer text, and how many input and output tokens were used.
    # Hint: the response has `.content` (a list of blocks, each with `.text`) and `.usage`.
    # raise NotImplementedError


if __name__ == "__main__":
    main()

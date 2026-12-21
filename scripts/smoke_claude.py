from anthropic import Anthropic
from dotenv import load_dotenv

load_dotenv()  # reads .env into the environment

client = Anthropic()  # reads ANTHROPIC_API_KEY automatically
msg = client.messages.create(
    model="claude-sonnet-5-5",
    max_tokens=200,
    messages=[{"role": "user", "content": "Hello"}],
)
print("".join(block.text for block in msg.content if block.type == "text"))

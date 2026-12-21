"""Verification for AI Scraper webhook deliveries."""


def verify_webhook(payload: bytes, headers: dict, secret: str):
    """Verify a Svix delivery using its original bytes before processing it."""
    from svix.webhooks import Webhook

    return Webhook(secret).verify(payload, headers)

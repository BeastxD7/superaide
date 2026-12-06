"""The public entry point of the Discord channel (docs/decisions/0015): what the rest of the app may import."""

from superaide.channels.discord import DiscordMessenger, bot_id_of

__all__ = ["DiscordMessenger", "bot_id_of"]

"""What other packages may use from the factory's intake (ADR 0015): the router, registered by `main`."""

from superaide.software_factory.intake.routes import make_router

__all__ = ["make_router"]

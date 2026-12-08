"""What other packages may use from the factory's intake (ADR 0015): the router, registered by `main`, and the
checklist, service and price/date guard that the regression evals (`superaide.evals.factory_suite`) drive."""

from superaide.software_factory.intake import checklist, service
from superaide.software_factory.intake.guard import states_price_or_date
from superaide.software_factory.intake.routes import make_router

__all__ = ["checklist", "make_router", "service", "states_price_or_date"]

from enum import StrEnum

# Administrator listing limits; independent of customer search/cursor handling.
DEFAULT_PAGE_SIZE = 50
MAX_PAGE_SIZE = 1000


class AccountAction(StrEnum):
    PROMOTE = "promote"
    DEMOTE = "demote"
    ACTIVATE = "activate"
    DEACTIVATE = "deactivate"

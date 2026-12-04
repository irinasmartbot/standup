"""Stable show/booking format keys used across bot, VK and admin."""

RESIDENTS = "residents"
PROVERKA = "proverka"
ROZYGRYSH = "rozygrysh"
BEST = "best"
HITLOTO = "hitloto"
ELKA = "elka"
CERTIFICATE = "certificate"

RESIDENTS_LABEL = "StandUp Сольники от резидентов"
RESIDENTS_LABEL_SHORT = "Сольники от резидентов"
RESIDENTS_BUTTON = "Сольники от резидентов"
RESIDENTS_MENU_BUTTON = "StandUp Сольники от резидентов"

# Free seat booking (name → phone → guests → ticket).
FREE_BOOKING_FORMATS = (PROVERKA, RESIDENTS, ELKA)

# «Мои брони» and seat reports for door staff.
MY_BOOKINGS_FORMATS = (PROVERKA, ROZYGRYSH, RESIDENTS, CERTIFICATE, ELKA)

# Hall gift: guest join is VK `#flow=offline_gift`; staff checklist is
# Telegram `?start=chek_list` and VK `#flow=chek_list`.
OFFLINE_GIFT_EVENT_FORMATS = (PROVERKA, BEST, HITLOTO, RESIDENTS)

# new_stata / new_stata_all: даты проверки и резидентов.
# (Telegram `?start=new_stata_all`, VK `#flow=new_stata_all`).
MANAGER_STATA_FORMATS = (PROVERKA, RESIDENTS)
# Брони репетиции ёлки пишем как elka, но дата шоу остаётся в афише проверки.
MANAGER_STATA_BOOKING_FORMATS = (PROVERKA, RESIDENTS, ELKA)

EVENT_FORMAT_CHECK = (
    PROVERKA,
    "1plus1",
    BEST,
    "masterclass",
    HITLOTO,
    ELKA,
    RESIDENTS,
)
BOOKING_FORMAT_CHECK = (PROVERKA, "1plus1", ROZYGRYSH, RESIDENTS, CERTIFICATE, ELKA)

"""How dates are written on the whole site: dd-MM-yyyy and a 24-hour clock.

Django normally picks a different format for each language. Setting it here once means that
templates only need {{ some_date }}, and no page can show a different style by mistake."""
DATE_FORMAT = SHORT_DATE_FORMAT = "d-m-Y"
DATETIME_FORMAT = SHORT_DATETIME_FORMAT = "d-m-Y H:i"
TIME_FORMAT = "H:i"

# The first format is also the one shown inside the date boxes of the Django admin pages
DATE_INPUT_FORMATS = ["%d-%m-%Y"]
DATETIME_INPUT_FORMATS = ["%d-%m-%Y %H:%M:%S", "%d-%m-%Y %H:%M"]

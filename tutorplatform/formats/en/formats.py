"""How dates are written on the whole site: dd-MM-yyyy and a 12-hour clock with AM/PM.

Django normally picks a different format for each language. Setting it here once means that
templates only need {{ some_date }}, and no page can show a different style by mistake."""
DATE_FORMAT = SHORT_DATE_FORMAT = "d-m-Y"
DATETIME_FORMAT = SHORT_DATETIME_FORMAT = "d-m-Y g:i A"
TIME_FORMAT = "g:i A"

# The first format is also the one shown inside the date boxes of the Django admin pages
DATE_INPUT_FORMATS = ["%d-%m-%Y"]
TIME_INPUT_FORMATS = ["%I:%M:%S %p", "%I:%M %p", "%H:%M:%S", "%H:%M"]
DATETIME_INPUT_FORMATS = [f"%d-%m-%Y {time}" for time in TIME_INPUT_FORMATS]

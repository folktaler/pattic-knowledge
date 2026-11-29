"""Standard 5-field cron expressions: minute hour day-of-month month day-of-week (0 or 7 = Sunday)."""
from django.core.exceptions import ValidationError

BOUNDS = [(0, 59), (0, 23), (1, 31), (1, 12), (0, 7)]


def parse(expr):
    """Return the allowed values of each field. Raises ValueError."""
    fields = expr.split()
    if len(fields) != 5:
        raise ValueError('Use five fields: minute hour day-of-month month day-of-week.')
    sets = []
    for field, (lo, hi) in zip(fields, BOUNDS):
        values = set()
        for part in field.split(','):
            base, _, step = part.partition('/')
            start, _, end = base.partition('-')
            first, last = (lo, hi) if base == '*' else (int(start), int(end or (hi if step else start)))
            if not lo <= first <= last <= hi or int(step or 1) < 1:
                raise ValueError(f'"{part}" is out of range {lo}–{hi}.')
            values.update(range(first, last + 1, int(step or 1)))
        sets.append(values)
    sets[4] = {day % 7 for day in sets[4]}
    return fields, sets


def matches(expr, moment):
    fields, (minutes, hours, days, months, weekdays) = parse(expr)
    day, weekday = moment.day in days, moment.isoweekday() % 7 in weekdays
    # As in cron, a restricted day-of-month and day-of-week match either.
    day_ok = (day or weekday) if '*' not in (fields[2], fields[4]) else (day and weekday)
    return moment.minute in minutes and moment.hour in hours and moment.month in months and day_ok


def validate(expr):
    try:
        parse(expr)
    except ValueError as error:
        raise ValidationError(f'Invalid cron expression. {error}')

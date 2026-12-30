"""Data structures and algorithms used by the platform.

Each structure is written out by hand (not taken from a library) because the way it
stores its data is what makes the algorithm efficient:
  * LinkedQueue  - a queue built on a singly linked list (fair, first-come matching)
  * Stack        - a stack built on a Python list (undo for cancelled lessons)
  * busy_grid    - a 2D array [day][time slot] (finding the first free time)
  * search_time_zones - binary search in a sorted array (the time zone search box)
"""
from datetime import datetime, time, timedelta
from zoneinfo import available_timezones

from django.db import transaction
from django.db.models import Max
from django.utils import timezone

from . import services
from .middleware import zone_for
from .models import Lesson, LessonCancellation, Notification, TeacherProfile


# ---------------------------------------------------------------- linked list queue
class Node:
    """One element of a singly linked list: the data and a pointer to the next node."""

    def __init__(self, data):
        self.data = data
        self.next = None


class LinkedQueue:
    """FIFO queue. New items join at the tail and leave from the head, so both
    enqueue and dequeue are O(1); list.pop(0) would shift every item (O(n))."""

    def __init__(self):
        self.head = None
        self.tail = None
        self.size = 0

    def is_empty(self):
        return self.head is None

    def enqueue(self, data):
        node = Node(data)
        if self.tail is None:          # empty queue: the new node is both ends
            self.head = node
        else:
            self.tail.next = node      # link the old tail to the new node
        self.tail = node
        self.size += 1

    def dequeue(self):
        if self.head is None:
            raise IndexError("dequeue from an empty queue")
        node = self.head
        self.head = node.next          # the second node becomes the head
        if self.head is None:          # queue is now empty, so reset the tail too
            self.tail = None
        self.size -= 1
        return node.data

    def __len__(self):
        return self.size


def fifo_trial_matching():
    """Propose one pending tutor for every waiting student, first come first served.

    Students join the queue in the order they finished the diagnostic test. Each one
    is given the matching tutor with the fewest proposals so far, so trial lessons are
    shared fairly. Returns a 1D array (list) of (student, teacher or None) pairs."""
    queue = LinkedQueue()
    waiting = (services.students_waiting_for_trial()
               .annotate(finished=Max("attempts__submitted_at"))
               .order_by("finished", "pk"))
    for student in waiting:
        queue.enqueue(student)

    teachers = list(TeacherProfile.objects
                    .filter(application_status=TeacherProfile.Status.PENDING)
                    .select_related("user").prefetch_related("preferred_levels"))
    load = [0] * len(teachers)         # 1D array parallel to teachers: proposals so far
    pairs = []
    while not queue.is_empty():
        student = queue.dequeue()
        best = -1
        for i in range(len(teachers)):   # linear search for the least-loaded match
            if student.current_level in teachers[i].preferred_levels.all():
                if best == -1 or load[i] < load[best]:
                    best = i
        if best == -1:
            pairs.append((student, None))
        else:
            load[best] += 1
            pairs.append((student, teachers[best]))
    return pairs


# ---------------------------------------------------------------- 2D array timetable
DAYS = 7
FIRST_HOUR = 8                       # the grid starts at 08:00
SLOT_MINUTES = 30
SLOTS_PER_DAY = 28                   # 08:00 - 22:00 in 30-minute slots
MIN_NOTICE = timedelta(hours=1)      # never suggest a lesson starting within the hour


def busy_grid(lessons, first_day, zone):
    """Return a 2D array grid[day][slot] that is True where a lesson already takes place."""
    grid = [[False] * SLOTS_PER_DAY for _ in range(DAYS)]
    for lesson in lessons:
        start = timezone.localtime(lesson.start_time, zone)
        day = (start.date() - first_day).days
        if 0 <= day < DAYS:
            start_min = (start.hour - FIRST_HOUR) * 60 + start.minute
            end_min = start_min + lesson.duration_minutes
            first = start_min // SLOT_MINUTES
            last = -(-end_min // SLOT_MINUTES)          # round up: a part-slot is busy
            for slot in range(max(first, 0), min(last, SLOTS_PER_DAY)):
                grid[day][slot] = True
    return grid


def first_common_free_slot(teacher, student, duration_minutes=30, now=None):
    """Earliest start in the next 7 days (student's time zone) when both people are free."""
    zone = zone_for(student.user.time_zone)
    now = timezone.localtime(now or timezone.now(), zone)
    first_day = now.date()
    window = Lesson.objects.filter(status=Lesson.Status.SCHEDULED,
                                   start_time__gte=now - timedelta(days=1),
                                   start_time__lt=now + timedelta(days=DAYS + 1))
    teacher_grid = busy_grid(window.filter(teacher=teacher), first_day, zone)
    student_grid = busy_grid(window.filter(student=student), first_day, zone)
    needed = -(-duration_minutes // SLOT_MINUTES)       # slots needed, rounded up

    for day in range(DAYS):
        slot = 0
        while slot <= SLOTS_PER_DAY - needed:
            run = 0                                      # length of the free run here
            while run < needed and not teacher_grid[day][slot + run] \
                    and not student_grid[day][slot + run]:
                run += 1
            if run == needed:
                start = datetime.combine(first_day + timedelta(days=day), time(FIRST_HOUR),
                                         tzinfo=zone) + timedelta(minutes=slot * SLOT_MINUTES)
                if start >= now + MIN_NOTICE:
                    return start
                slot += 1                                # too soon: try the next slot
            else:
                slot += run + 1                          # jump past the busy slot
    return None


# ---------------------------------------------------------------- binary search (time zones)
TIME_ZONES = sorted(available_timezones())


def search_key(text):
    """Write names and search text the same way, so "addis ababa" finds "Africa/Addis_Ababa"."""
    return " ".join(text.lower().replace("_", " ").split())


def build_zone_index(names):
    """Return a sorted array of (key, zone name) pairs, the order that binary search needs.

    A zone is stored under its full name and under each later part, because people type
    their city: "Africa/Addis_Ababa" is found from "africa/addis ababa" and "addis ababa"."""
    index = []
    for name in names:
        parts = search_key(name).split("/")
        for i in range(len(parts)):
            index.append(("/".join(parts[i:]), name))
    return sorted(index)


# Built once when the server starts: sorting is O(n log n), but every search after it is fast
ZONE_INDEX = build_zone_index(TIME_ZONES)


def first_match(index, prefix):
    """Binary search: the position of the first key that is not alphabetically before the prefix.

    Each step halves the part still to be searched, so about 1,200 keys need at most 11
    comparisons (O(log n)); a linear search would need up to 1,200 (O(n))."""
    low, high = 0, len(index)
    while low < high:
        middle = (low + high) // 2
        if index[middle][0] < prefix:
            low = middle + 1               # the match can only be to the right of the middle
        else:
            high = middle                  # the middle may be the first match, so keep it
    return low


def search_time_zones(text, index=ZONE_INDEX):
    """Return the time zones whose full name, or whose city, starts with the text."""
    prefix = search_key(text)
    if not prefix:
        return []
    found = {}                             # a dict keeps the order and removes duplicates
    position = first_match(index, prefix)
    # The array is sorted, so all the matches stand next to each other after the first one
    while position < len(index) and index[position][0].startswith(prefix):
        found[index[position][1]] = True
        position += 1
    return list(found)


# ---------------------------------------------------------------- stack (undo)
class Stack:
    """LIFO stack stored in a Python list (a dynamic 1D array). Pushing and popping at
    the end of the list are O(1), so no linked list is needed here."""

    def __init__(self, items=None, limit=10):
        self.items = list(items or [])[-limit:]
        self.limit = limit

    def push(self, item):
        self.items.append(item)
        if len(self.items) > self.limit:   # keep only the most recent actions
            self.items.pop(0)

    def pop(self):
        if self.is_empty():
            raise IndexError("pop from an empty stack")
        return self.items.pop()

    def peek(self):
        return self.items[-1] if self.items else None

    def is_empty(self):
        return len(self.items) == 0

    def __len__(self):
        return len(self.items)


@transaction.atomic
def undo_last_cancellation(user, stack, now=None):
    """Pop cancelled lessons (most recent first) until one can be restored.

    A lesson is skipped if it has already started or its time has been taken since."""
    now = now or timezone.now()
    while not stack.is_empty():
        lesson = (Lesson.objects.filter(pk=stack.pop(), teacher__user=user,
                                        status=Lesson.Status.CANCELLED)
                  .select_related("teacher", "student").first())
        if lesson is None or lesson.start_time <= now:
            continue
        if not services.is_free(lesson.teacher, lesson.student, lesson.start_time,
                                lesson.duration_minutes, ignore_lesson=lesson):
            continue
        lesson.status = Lesson.Status.SCHEDULED
        lesson.save(update_fields=["status"])
        LessonCancellation.objects.filter(lesson=lesson).delete()
        for admin in services.admins():
            Notification.objects.create(recipient=admin, lesson=lesson, kind=Notification.Kind.CANCEL,
                                        message=f"Lesson {lesson.pk} restored by {user} (undo)")
        # The student was told that it was cancelled, so must also hear that it takes place
        services.email_student(lesson, "Lesson restored", "Your lesson takes place after all.")
        return lesson
    return None

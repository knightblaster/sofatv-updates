"""Pure validation for local recording date/time selections."""
import datetime as dt
import time


def local_timestamp(year,month,day,hour,minute):
    # Reject invalid dates and nonexistent local DST times rather than silently
    # normalizing them to a different day or hour.
    value=dt.datetime(int(year),int(month),int(day),int(hour),int(minute))
    stamp=int(time.mktime(value.timetuple()))
    if time.localtime(stamp)[:5]!=(value.year,value.month,value.day,value.hour,value.minute):
        raise ValueError('That local time does not exist. Choose a different time.')
    return stamp


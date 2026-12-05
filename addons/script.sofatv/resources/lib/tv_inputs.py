"""D-pad date/time pickers. Cancelling never applies partial values."""
import calendar
import datetime as dt
import time
from .ui_dialogs import select
from .date_models import local_timestamp


def pick_date(title,value):
    current=dt.datetime.fromtimestamp(value)
    today=dt.date.today();days=[today+dt.timedelta(days=i) for i in range(60)]
    index=next((i for i,day in enumerate(days) if day==current.date()),0)
    chosen=select(title,[('Today · ' if i==0 else 'Tomorrow · ' if i==1 else '')+day.strftime('%a %d %b %Y') for i,day in enumerate(days)]+['Choose another date…'],preselect=index,description='Box local time. Use arrows and OK; Back cancels.')
    if chosen<0:return None
    if chosen<len(days):return days[chosen]
    years=list(range(min(today.year,current.year),max(today.year+5,current.year)+1))
    year=select('Year',[str(y) for y in years],preselect=years.index(current.year))
    if year<0:return None
    month=select('Month',[calendar.month_name[i] for i in range(1,13)],preselect=current.month-1)
    if month<0:return None
    maximum=calendar.monthrange(years[year],month+1)[1]
    day=select('Day',[str(i) for i in range(1,maximum+1)],preselect=min(current.day,maximum)-1)
    if day<0:return None
    return dt.date(years[year],month+1,day+1)


def pick_time(title,value):
    hour=select(title+' · hour',['%02d:00'%i for i in range(24)],preselect=value.hour,
                description='24-hour box local time. Back cancels.')
    if hour<0:return None
    minute=select(title+' · minute',['%02d:%02d'%(hour,i) for i in range(60)],preselect=value.minute)
    return dt.time(hour,minute) if minute>=0 else None


def pick_datetime(title,value):
    current=dt.datetime.fromtimestamp(value).replace(second=0,microsecond=0)
    while True:
        chosen=select(title,['Day · '+current.strftime('%a %d %b %Y'),'Time · '+current.strftime('%H:%M'),'Use this date and time'],
                      preselect=2,description='Arrows select; OK changes a value. Back cancels without changing the timer.')
        if chosen<0:return None
        if chosen==0:
            day=pick_date(title,int(time.mktime(current.timetuple())))
            if day is not None:current=dt.datetime.combine(day,current.time())
        elif chosen==1:
            clock=pick_time(title,current)
            if clock is not None:current=dt.datetime.combine(current.date(),clock)
        elif chosen==2:
            try:return local_timestamp(current.year,current.month,current.day,current.hour,current.minute)
            except ValueError as exc:select('Choose a valid time',['Back'],description=str(exc))


def pick_days(selected=None):
    days=set([dt.date.today().weekday()] if selected is None else selected)
    labels=['Monday','Tuesday','Wednesday','Thursday','Friday','Saturday','Sunday']
    while True:
        chosen=select('Days of the week',[('✓ ' if i in days else '○ ')+label for i,label in enumerate(labels)]+['Use selected days'],preselect=7,
                      description='Choose days to toggle them, then Use selected days. Back cancels.')
        if chosen<0:return None
        if chosen==7:
            if days:return sorted(days)
            select('Choose at least one day',['Back'],description='A weekly timer needs one or more days.');continue
        if chosen in days:days.remove(chosen)
        else:days.add(chosen)


def pick_duration(default=120):
    choices=[15,30,45,60,90,120,150,180,240,300,360,480,720,1440,2880]
    selected=min(range(len(choices)),key=lambda i:abs(choices[i]-default))
    chosen=select('Recording duration',[(str(v)+' minutes') if v<60 else ('%g hours'%(v/60)) for v in choices],preselect=selected)
    return choices[chosen]*60 if chosen>=0 else None

"""Build server-owned read proposals from validated fields. No model simulation."""
import datetime
from fastapi import HTTPException
from supervisor.models import SlotValues, VEHICLE_TYPES, FEATURES

def search_proposal(context):
    try:
        s = SlotValues.model_validate(context)
        start, end = map(datetime.datetime.fromisoformat, (s.start_time, s.end_time))
        if (not s.origin or s.vehicle_type not in VEHICLE_TYPES or not start.tzinfo
            or not end.tzinfo or end <= start or not set(s.required_features) <= FEATURES):
            raise ValueError()
    except (ValueError, TypeError):
        raise HTTPException(422, 'Incomplete or invalid search constraints') from None
    args={'origin':s.origin,'vehicle_type':s.vehicle_type,'start_time':s.start_time,'end_time':s.end_time}
    if s.required_features:
        args['features']=','.join(s.required_features)
    tool='search_parking_filtered' if s.required_features else 'search_parking'
    return {'status':'READY_FOR_SAFETY_REVIEW','intent':'search_parking',
            'slots':s.model_dump(exclude_none=True),'proposed_tool_calls':[
                {'execution_order':1,'tool':tool,'phase':'read','arguments':args}]}

"""TEST DOUBLE: approximation of stage table only."""
class Node(dict):pass

def build(roles_present,round_no):
    stages=['open','guard','wolf','witch_heal','witch_poison','seer','seer_result','seer_close','dawn']
    needs={'guard':'guard','wolf':'wolf','witch_heal':'witch','witch_poison':'witch','seer':'seer','seer_result':'seer','seer_close':'seer'}
    return [Node(id=x) for x in stages if needs.get(x,None) in (None,*roles_present)]

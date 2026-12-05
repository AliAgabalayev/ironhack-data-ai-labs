def toFloat(s):
    try:
        return float(s)
    except (ValueError, TypeError):
        return None

def cleanString(s):
    return str(s).strip().lower()
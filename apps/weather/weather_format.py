"""Pure formatting helpers for the Weather app."""

WMO_CODES = {
    0: "clear",
    1: "mostly clear",
    2: "partly cloudy",
    3: "overcast",
    45: "fog",
    48: "icy fog",
    51: "light drizzle",
    53: "drizzle",
    55: "heavy drizzle",
    56: "freezing drizzle",
    57: "freezing drizzle",
    61: "light rain",
    63: "rain",
    65: "heavy rain",
    66: "freezing rain",
    67: "freezing rain",
    71: "light snow",
    73: "snow",
    75: "heavy snow",
    77: "snow grains",
    80: "light showers",
    81: "showers",
    82: "heavy showers",
    85: "snow showers",
    86: "heavy snow showers",
    95: "thunderstorm",
    96: "thunderstorm with hail",
    99: "severe thunderstorm",
}

WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
SEVERITY_RANK = {"extreme": 0, "severe": 1, "moderate": 2, "minor": 3, "unknown": 4}


def describe_code(code):
    """Return a compact description for a WMO weather code."""
    try:
        code = int(code)
    except Exception:
        return "unknown"
    return WMO_CODES.get(code, "code %d" % code)


def fit_bytes(text, max_bytes):
    """Trim UTF-8 text to at most ``max_bytes`` bytes without splitting a char."""
    text = str(text or "")
    max_bytes = int(max_bytes or 0)
    if max_bytes <= 0:
        return ""
    if len(text.encode("utf-8")) <= max_bytes:
        return text
    out = []
    used = 0
    suffix = "..."
    suffix_len = len(suffix)
    for ch in text:
        need = len(ch.encode("utf-8"))
        if used + need > max_bytes - suffix_len:
            break
        out.append(ch)
        used += need
    if not out:
        return text[:max_bytes] if max_bytes else ""
    return "".join(out) + suffix


def _number(value):
    if isinstance(value, bool) or value is None:
        return None
    try:
        return float(value)
    except Exception:
        return None


def _rounded(value):
    number = _number(value)
    if number is None:
        return None
    return int(round(number))


def _weekday(date_text):
    try:
        parts = str(date_text).split("-")
        y = int(parts[0])
        m = int(parts[1])
        d = int(parts[2])
        # Sakamoto's algorithm, enough for daily labels.
        t = (0, 3, 2, 5, 0, 3, 5, 1, 4, 6, 2, 4)
        if m < 3:
            y -= 1
        wd = (y + y // 4 - y // 100 + y // 400 + t[m - 1] + d) % 7
        return WEEKDAYS[(wd + 6) % 7]
    except Exception:
        return ""


def _daily_at(daily, key, index):
    values = daily.get(key)
    if not isinstance(values, list) or index >= len(values):
        return None
    return values[index]


def render_forecast(label, doc, units="metric", max_bytes=140):
    """Render a compact Open-Meteo forecast line within ``max_bytes``."""
    if not isinstance(doc, dict):
        raise ValueError("forecast data is not an object")
    current = doc.get("current")
    current = current if isinstance(current, dict) else {}
    daily = doc.get("daily")
    daily = daily if isinstance(daily, dict) else {}
    unit = "F" if units == "imperial" else "C"
    now_temp = _rounded(current.get("temperature_2m"))
    now_code = current.get("weather_code")
    if now_temp is None:
        now_temp = _rounded(_daily_at(daily, "temperature_2m_max", 0))
    if now_temp is None:
        raise ValueError("forecast has no temperature")
    if now_code is None:
        now_code = _daily_at(daily, "weather_code", 0)
    rain = _rounded(current.get("precipitation_probability"))
    if rain is None:
        rain = _rounded(_daily_at(daily, "precipitation_probability_max", 0))
    high = _rounded(_daily_at(daily, "temperature_2m_max", 0))
    low = _rounded(_daily_at(daily, "temperature_2m_min", 0))
    label = fit_bytes(str(label or "").strip(), 24)
    text = "%s: now %d%s %s" % (
        label, now_temp, unit, describe_code(now_code)
    ) if label else "now %d%s %s" % (now_temp, unit, describe_code(now_code))
    if rain is not None:
        text += ", rain %d%%" % rain
    if high is not None and low is not None:
        text += "; today %d/%d" % (high, low)
    day2_high = _rounded(_daily_at(daily, "temperature_2m_max", 1))
    day2_low = _rounded(_daily_at(daily, "temperature_2m_min", 1))
    day2_time = _daily_at(daily, "time", 1)
    if day2_high is not None and day2_low is not None:
        name = _weekday(day2_time)
        if name:
            text += ", %s %d/%d" % (name, day2_high, day2_low)
        else:
            text += ", next %d/%d" % (day2_high, day2_low)
    return fit_bytes(text, max_bytes)


def _geocode_label(item):
    name = str(item.get("name") or "").strip()
    admin = str(item.get("admin1") or "").strip()
    country = str(item.get("country_code") or "").strip()
    if name and admin:
        return "%s, %s" % (name, admin)
    if name and country:
        return "%s, %s" % (name, country)
    return name


def parse_geocode(doc):
    """Return the first geocoding result or raise ValueError."""
    if not isinstance(doc, dict):
        raise ValueError("geocoding response is not an object")
    results = doc.get("results")
    if not isinstance(results, list) or not results:
        raise ValueError("location not found")
    item = results[0]
    if not isinstance(item, dict):
        raise ValueError("location not found")
    lat = _number(item.get("latitude"))
    lon = _number(item.get("longitude"))
    name = str(item.get("name") or "").strip()
    if lat is None or lon is None or not name:
        raise ValueError("location not found")
    if lat < -90 or lat > 90 or lon < -180 or lon > 180:
        raise ValueError("location coordinates out of range")
    return {
        "label": _geocode_label(item),
        "latitude": lat,
        "longitude": lon,
        "timezone": str(item.get("timezone") or ""),
        "country_code": str(item.get("country_code") or ""),
    }


def filter_alerts(doc, severities):
    """Extract active NWS alerts matching the severity allowlist."""
    if not isinstance(doc, dict):
        return []
    wanted = set()
    for item in severities or []:
        wanted.add(str(item).lower())
    features = doc.get("features")
    if not isinstance(features, list):
        return []
    out = []
    for feature in features:
        if not isinstance(feature, dict):
            continue
        props = feature.get("properties")
        if not isinstance(props, dict):
            continue
        severity = str(props.get("severity") or "Unknown")
        if wanted and severity.lower() not in wanted:
            continue
        ident = props.get("id") or feature.get("id") or ""
        event = str(props.get("event") or "Weather alert")
        area = str(props.get("areaDesc") or "")
        first_area = area.split(";", 1)[0].strip()
        alert_id = str(ident)
        if not alert_id:
            alert_id = "%s|%s|%s" % (
                event, props.get("onset") or props.get("effective") or "",
                props.get("expires") or "",
            )
        out.append({
            "id": alert_id,
            "event": event,
            "severity": severity,
            "area": first_area,
            "headline": str(props.get("headline") or ""),
            "expires": str(props.get("expires") or ""),
        })
    out.sort(key=lambda item: (SEVERITY_RANK.get(item["severity"].lower(), 9), item["event"]))
    return out


def render_alert(alert, max_bytes=140):
    """Render one compact channel alert message."""
    severity = alert.get("severity") or "Unknown"
    event = alert.get("event") or "Weather alert"
    area = alert.get("area") or ""
    text = "ALERT %s: %s" % (severity, event)
    if area:
        text += " (%s)" % area
    return fit_bytes(text, max_bytes)

"""Read location text such as "Remote, US" or "Hybrid - Columbus, OH"."""

import re

STATES = {
    "Alabama": "AL", "Alaska": "AK", "Arizona": "AZ", "Arkansas": "AR", "California": "CA",
    "Colorado": "CO", "Connecticut": "CT", "Delaware": "DE", "Florida": "FL", "Georgia": "GA",
    "Hawaii": "HI", "Idaho": "ID", "Illinois": "IL", "Indiana": "IN", "Iowa": "IA",
    "Kansas": "KS", "Kentucky": "KY", "Louisiana": "LA", "Maine": "ME", "Maryland": "MD",
    "Massachusetts": "MA", "Michigan": "MI", "Minnesota": "MN", "Mississippi": "MS",
    "Missouri": "MO", "Montana": "MT", "Nebraska": "NE", "Nevada": "NV", "New Hampshire": "NH",
    "New Jersey": "NJ", "New Mexico": "NM", "New York": "NY", "North Carolina": "NC",
    "North Dakota": "ND", "Ohio": "OH", "Oklahoma": "OK", "Oregon": "OR", "Pennsylvania": "PA",
    "Rhode Island": "RI", "South Carolina": "SC", "South Dakota": "SD", "Tennessee": "TN",
    "Texas": "TX", "Utah": "UT", "Vermont": "VT", "Virginia": "VA", "Washington": "WA",
    "West Virginia": "WV", "Wisconsin": "WI", "Wyoming": "WY", "District of Columbia": "DC",
}
# These could also mean another country ("Berlin, DE", "Bangalore, IN"), so
# alone they do not prove a job is in the US. The state of Georgia is the same.
UNSURE_CODES = {"AR", "CO", "DE", "ID", "IL", "IN"}
SURE_CODES = sorted(set(STATES.values()) - UNSURE_CODES)

# Two-letter codes that feeds send in their own country field.
COUNTRIES = {
    "US": "United States", "CA": "Canada", "MX": "Mexico", "BR": "Brazil", "AR": "Argentina",
    "CL": "Chile", "CO": "Colombia", "PE": "Peru", "CR": "Costa Rica", "UY": "Uruguay",
    "GB": "United Kingdom", "IE": "Ireland", "FR": "France", "DE": "Germany", "ES": "Spain",
    "PT": "Portugal", "IT": "Italy", "NL": "Netherlands", "BE": "Belgium", "LU": "Luxembourg",
    "CH": "Switzerland", "AT": "Austria", "DK": "Denmark", "SE": "Sweden", "NO": "Norway",
    "FI": "Finland", "IS": "Iceland", "PL": "Poland", "CZ": "Czech Republic", "SK": "Slovakia",
    "HU": "Hungary", "RO": "Romania", "BG": "Bulgaria", "GR": "Greece", "HR": "Croatia",
    "RS": "Serbia", "SI": "Slovenia", "EE": "Estonia", "LV": "Latvia", "LT": "Lithuania",
    "UA": "Ukraine", "TR": "Turkey", "CY": "Cyprus", "MT": "Malta", "IL": "Israel",
    "AE": "United Arab Emirates", "SA": "Saudi Arabia", "QA": "Qatar", "EG": "Egypt",
    "ZA": "South Africa", "NG": "Nigeria", "KE": "Kenya", "IN": "India", "PK": "Pakistan",
    "BD": "Bangladesh", "LK": "Sri Lanka", "SG": "Singapore", "MY": "Malaysia",
    "TH": "Thailand", "VN": "Vietnam", "PH": "Philippines", "ID": "Indonesia", "CN": "China",
    "HK": "Hong Kong", "TW": "Taiwan", "JP": "Japan", "KR": "South Korea", "AU": "Australia",
    "NZ": "New Zealand",
}
OTHER_FOREIGN = ["UK", "England", "Scotland", "Wales", "Korea", "Czechia", "Türkiye", "UAE", "KSA",
                 "Europe", "European Union", "EU", "EMEA", "EMEIA", "APAC", "APJ", "LATAM",
                 "Latin America", "Armenia", "Azerbaijan", "Kazakhstan", "Uzbekistan",
                 "Morocco", "Tunisia", "Ghana", "Ethiopia", "Rwanda", "Uganda", "Tanzania", "Jordan",
                 "Lebanon", "Kuwait", "Bahrain", "Oman", "Nepal", "Cambodia", "Ecuador", "Bolivia",
                 "Paraguay", "Venezuela", "Guatemala", "Panama", "El Salvador", "Dominican Republic",
                 "Bosnia", "North Macedonia", "Albania", "Moldova", "Belarus", "Russia", "MEA",
                 "South America", "Asia", "Africa", "Middle East"]


def _any_of(words):
    return "|".join(re.escape(word) for word in words)


US_WORDS = r"U\.S\.A?\.?|(?:USA|US)\b|United States(?: of America)?\b"
US = re.compile(rf"\b(?:{US_WORDS})")
NOT_REALLY_US = re.compile(
    rf"\b(?:non[- ]|outside (?:of )?(?:the )?|exclud\w+ (?:the )?|except (?:the )?|(?:not|but) (?:the )?)(?:{US_WORDS})"
    rf"|\b(?:{US_WORDS})[- ](?:time ?zones?|hours)",
    re.I,
)
US_STATE_NAME = re.compile(rf"\b(?:{_any_of(name for name in STATES if name != 'Georgia')})\b")
US_STATE_CODE = re.compile(rf"(?:^|[,(\-–]\s*)(?:{_any_of(SURE_CODES)})(?=$|\s*[,()\-–]|\s+\d{{5}})")
UNSURE_CODE = re.compile(rf",\s*(?P<code>{_any_of(sorted(UNSURE_CODES))})(?=$|\s*[,()\-–])")
FOREIGN = re.compile(
    rf"\b(?<!New )(?:{_any_of([*(n for c, n in COUNTRIES.items() if c != 'US'), *OTHER_FOREIGN])})\b"
    r"|,\s*(?:ON|BC|QC|AB|MB|SK|NS|NB)\b"  # Canadian provinces
)

NOT_REMOTE = re.compile(r"\b(?:not?|non)[- ](?:[\w-]+ ){0,3}?remote\b|\bremote (?:\w+ )?not\b", re.I)
REMOTE = re.compile(r"\bremote\b|\bwork from home\b", re.I)
HYBRID = re.compile(r"\bhybrid\b", re.I)
NO_TOWN = re.compile(
    r"\b(?:multiple|various|several|locations?|flexible|anywhere|global|worldwide|nationwide"
    r"|north america|americas?|headquarters|hq|main|office|tbd|n/a)\b", re.I)
ONSITE = re.compile(r"\bon-?\s?site\b|\bin[- ](?:the[- ])?office\b", re.I)
# In a title the mode must stand apart: "(Remote)", "- Hybrid", ", Remote, US".
# In "Remote Sensing Engineer" it is part of a name.
TITLE_MODE = re.compile(
    r"(?:^|[(\[|,/:–—]|\s-)\s*(?P<mode>remote|hybrid|on-?site|in-office)(?: USA?)?\s*"
    r"(?:$|[)\]|,/:–—]|-\s)", re.I)


def split_locations(text):
    """Split "Remote, Canada; Remote, US" into its separate places."""
    return [part.strip() for part in re.split(r"\s*[;|•]\s*", text) if part.strip()]


def country_of(location, feed_country=""):
    """Return "us", "foreign" or "" when it is not settled.

    The feed's own country field beats a guess from the text ("CA" can be
    California or Canada). If the two clearly disagree, nothing is settled.
    """
    said = _country_in_text(location)
    if not feed_country:
        return said
    feed = _country_in_text(country_name(feed_country))
    if feed == "foreign" and US.search(NOT_REALLY_US.sub("", location)):
        return ""
    return "" if feed == "us" and said == "foreign" else feed


def _country_in_text(location):
    location = NOT_REALLY_US.sub("", location)
    if US.search(location):
        return "us"
    foreign = FOREIGN.search(location)
    state = US_STATE_NAME.search(location) or US_STATE_CODE.search(location)
    if foreign and state:
        return ""  # "Malta, NY" or "Milan, MI, Italy": let a person decide
    code = UNSURE_CODE.search(location)
    if foreign and code and COUNTRIES[code["code"]] != foreign.group():
        return ""  # "Peru, IN" is a town in Indiana; "Pune, IN, India" is clear
    return "foreign" if foreign else "us" if state else ""


def country_name(country):
    """Turn a code such as "CA" into "Canada"; leave a name as it is."""
    return COUNTRIES.get(country.upper(), country)


def with_country(location, country):
    """Add the feed's own country when the location text does not say the same."""
    country = country_name(country)
    if not location or not country:
        return location or country
    said = country_of(location)
    if said == "foreign" or (said and said == country_of(country)):
        return location
    return f"{location}, {country}"


def title_mode(title):
    """The work mode in a title, only where it stands apart from the job's name."""
    found = TITLE_MODE.search(title)
    if not found or len(modes_named(title)) > 1:  # "Remote/Hybrid Developer"
        return ""
    return mode_of(found["mode"])


def modes_named(text):
    """Every work mode the text names, also as part of a product name."""
    patterns = {"hybrid": HYBRID, "remote": REMOTE, "onsite": ONSITE}
    return [mode for mode, pattern in patterns.items() if pattern.search(text)]


def mode_of(text):
    """Return "hybrid", "remote", "onsite" or "" from words in the text."""
    if NOT_REMOTE.search(text):
        return ""
    if HYBRID.search(text):
        return "hybrid"
    if REMOTE.search(text):
        return "remote"
    return "onsite" if ONSITE.search(text) else ""


def is_vague(location):
    """True for "United States", "California" or "2 Locations": no town named."""
    if re.fullmatch(r"\s*\d+ locations?\s*", location, re.I):
        return True
    has_state_code = US_STATE_CODE.search(location)
    for pattern in (US, FOREIGN, US_STATE_CODE, REMOTE, HYBRID, ONSITE, NO_TOWN):
        location = pattern.sub(" ", location)
    left = re.sub(r"[\W\d_]+", " ", location).strip()
    # "New York" may be the state; "New York, NY" is the town.
    return not left or (left in STATES and not has_state_code)


def in_area(location, area):
    """True if every part of "Columbus, OH" is in the location, in any order."""
    location = _short_states(location)
    parts = [part.strip() for part in _short_states(area).split(",") if part.strip()]
    return bool(parts) and all(
        re.search(rf"(?<!\w){re.escape(part)}(?!\w)", location, re.I) for part in parts
    )


def _short_states(text):
    return US_STATE_NAME.sub(lambda match: STATES[match.group()], text)

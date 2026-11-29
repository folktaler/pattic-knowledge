from django.db import models


class OrganizationType(models.TextChoices):
    NATIONAL_GOVT = 'national_govt', 'National government'
    SUBNATIONAL_GOVT = 'subnational_govt', 'State / subnational government'
    INTERGOVERNMENTAL = 'intergovernmental', 'Intergovernmental'
    CORPORATE = 'corporate', 'Corporate'
    PRIVATE_FOUNDATION = 'private_foundation', 'Private foundation'
    ACADEMY = 'academy', 'Academy'
    UNIVERSITY = 'university', 'University'
    RESEARCH_INSTITUTE = 'research_institute', 'Research institute'


class GrantType(models.TextChoices):
    RESEARCH_GRANT = 'research_grant', 'Research grant'
    FELLOWSHIP = 'fellowship', 'Fellowship'
    SCHOLARSHIP = 'scholarship', 'Scholarship'
    TRAVEL_GRANT = 'travel_grant', 'Travel grant'
    EVENT_GRANT = 'event_grant', 'Conference / event grant'
    AWARD_PRIZE = 'award_prize', 'Award / prize'
    INFRASTRUCTURE = 'infrastructure', 'Infrastructure'
    INNOVATION_STARTUP = 'innovation_startup', 'Innovation / startup'


class ApplicantType(models.TextChoices):
    INDIVIDUAL = 'individual', 'Individual'
    TEAM = 'team', 'Team'
    INSTITUTION = 'institution', 'Institution'


class CareerStage(models.TextChoices):
    SCHOOL = 'school', 'School'
    UNDERGRADUATE = 'undergraduate', 'Undergraduate'
    POSTGRADUATE = 'postgraduate', 'Postgraduate'
    DOCTORAL_CANDIDATE = 'doctoral_candidate', 'Doctoral candidate'
    POSTDOC = 'postdoc', 'Postdoc'
    EARLY_CAREER_RESEARCHER = 'early_career_researcher', 'Early-career researcher'
    MID_CAREER = 'mid_career', 'Mid-career'
    SENIOR = 'senior', 'Senior'
    ANY = 'any', 'Any'


class Qualification(models.IntegerChoices):
    """Ordered, so "highest qualification ≥ minimum" is a numeric comparison."""
    NONE = 0, 'None'
    SECONDARY = 1, 'Secondary'
    BACHELORS = 2, "Bachelor's"
    MASTERS = 3, "Master's"
    DOCTORATE = 4, 'Doctorate'


class EmploymentRequirement(models.TextChoices):
    NONE = 'none', 'None'
    AFFILIATED = 'affiliated_with_eligible_host', 'Affiliated with an eligible host'
    PERMANENT = 'permanent_position', 'Permanent position'


class RestrictedTo(models.TextChoices):
    WOMEN = 'women', 'Women'
    DISABILITY = 'disability', 'Persons with disabilities'
    CAREER_BREAK = 'career_break', 'Returning from a career break'
    UNDERREPRESENTED = 'underrepresented_groups', 'Underrepresented groups'
    INDIGENOUS = 'indigenous', 'Indigenous'


class HostInstitutionType(models.TextChoices):
    PUBLIC_UNIVERSITY = 'public_university', 'Public university'
    PRIVATE_UNIVERSITY = 'private_university', 'Private university'
    PUBLIC_RESEARCH_INSTITUTE = 'public_research_institute', 'Public research institute'
    PRIVATE_RESEARCH_ORG = 'private_research_org', 'Private research organisation'
    GOVERNMENT_LAB = 'government_lab', 'Government lab'
    HOSPITAL = 'hospital', 'Hospital'
    NONPROFIT = 'nonprofit', 'Non-profit'
    STARTUP = 'startup', 'Startup'
    COMPANY = 'company', 'Company'
    ANY = 'any', 'Any'


class CountryRule(models.TextChoices):
    ANY = 'any', 'Any country'
    ONLY = 'only', 'Only these countries'
    EXCEPT = 'except', 'All except these countries'


class Currency(models.TextChoices):
    AUD = 'AUD', 'AUD — Australian dollar'
    CAD = 'CAD', 'CAD — Canadian dollar'
    CHF = 'CHF', 'CHF — Swiss franc'
    CNY = 'CNY', 'CNY — Chinese yuan'
    DKK = 'DKK', 'DKK — Danish krone'
    EUR = 'EUR', 'EUR — Euro'
    GBP = 'GBP', 'GBP — Pound sterling'
    INR = 'INR', 'INR — Indian rupee'
    JPY = 'JPY', 'JPY — Japanese yen'
    KRW = 'KRW', 'KRW — South Korean won'
    NOK = 'NOK', 'NOK — Norwegian krone'
    NZD = 'NZD', 'NZD — New Zealand dollar'
    SEK = 'SEK', 'SEK — Swedish krona'
    SGD = 'SGD', 'SGD — Singapore dollar'
    USD = 'USD', 'USD — US dollar'


class AmountPeriod(models.TextChoices):
    TOTAL = 'total', 'Total'
    PER_YEAR = 'per_year', 'Per year'
    PER_MONTH = 'per_month', 'Per month'


class CoveredCost(models.TextChoices):
    STIPEND = 'stipend', 'Stipend / salary'
    TRAVEL = 'travel', 'Travel'
    REGISTRATION = 'registration', 'Registration fees'
    ACCOMMODATION = 'accommodation', 'Accommodation / living'
    EQUIPMENT = 'equipment', 'Equipment'
    CONSUMABLES = 'consumables', 'Consumables'
    PERSONNEL = 'personnel', 'Research personnel'
    OVERHEADS = 'overheads', 'Overheads'
    OTHER = 'other', 'Other'


class ApplicationMode(models.TextChoices):
    DIRECT = 'direct', 'Direct application'
    NOMINATION = 'nomination', 'Nomination'
    INVITATION = 'invitation', 'By invitation'


class JobStatus(models.TextChoices):
    QUEUED = 'queued', 'Queued'
    CANCELLED = 'cancelled', 'Cancelled'
    RUNNING = 'running', 'Running'
    SUCCESS = 'success', 'Success'
    PARTIAL = 'partial', 'Partial'
    FAILED = 'failed', 'Failed'


class DocKind(models.TextChoices):
    NEW_CALL = 'new_call', 'New call'
    CORRIGENDUM = 'corrigendum', 'Corrigendum / extension'
    RESULT = 'result', 'Result'
    NOT_A_CALL = 'not_a_call', 'Not a call'


class ExtractionStatus(models.TextChoices):
    PENDING = 'pending', 'Pending'
    APPLIED = 'applied', 'Applied'
    REJECTED = 'rejected', 'Rejected'
    DUPLICATE = 'duplicate', 'Duplicate'
    NEEDS_SOURCE = 'needs_source', 'Needs official source'


class SuggestionKind(models.TextChoices):
    NEW_SCHEME = 'new_scheme', 'New scheme'
    CORRECTION = 'correction', 'Correction'


class SuggestionStatus(models.TextChoices):
    NEW = 'new', 'New'
    ACCEPTED = 'accepted', 'Accepted'
    REJECTED = 'rejected', 'Rejected'


class WorkerStatus(models.TextChoices):
    STARTING = 'starting', 'Starting'
    RUNNING = 'running', 'Running'
    STOPPING = 'stopping', 'Stopping'
    DESTROYING = 'destroying', 'Destroying'
    DONE = 'done', 'Done'

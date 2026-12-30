"""
Collateral valuation models.
Valuation is per building; unit prices are per SubWork per woreda (City).
"""
from decimal import Decimal
from django.db import models
from django.conf import settings


# ---------- Construction catalog (DECSI ዝርዝር ስራሕ) ----------

class MainWork(models.Model):
    """Level 1: ጠቅላላ ስራሕ (e.g. Foundation, Concrete, Wall, Roofing)."""
    name = models.CharField(max_length=255)
    order = models.PositiveIntegerField(default=0, help_text="Display order")

    class Meta:
        ordering = ['order', 'name']

    def __str__(self):
        return self.name


class SubWork(models.Model):
    """Level 2: under MainWork (e.g. Columns, Beams, Slabs under Concrete)."""
    main_work = models.ForeignKey(MainWork, on_delete=models.CASCADE)
    name = models.CharField(max_length=255)
    order = models.DecimalField(
        max_digits=6, decimal_places=2, default=Decimal('0'),
        help_text="Order number e.g. 1.1, 1.2 (related to main work)",
    )

    class Meta:
        ordering = ['main_work', 'order', 'name']
        unique_together = [('main_work', 'name')]

    def __str__(self):
        return f"{self.main_work.name} → {self.name}"


class SubSubWork(models.Model):
    """Level 3: under SubWork (e.g. Reinforced Concrete Column C25)."""
    sub_work = models.ForeignKey(SubWork, on_delete=models.CASCADE)
    name = models.CharField(max_length=255)
    unit_measure = models.CharField(max_length=50, blank=True, help_text="e.g. m², m³")
    order = models.CharField(
        max_length=20, default='0',
        help_text="Order number e.g. 1.1.1, 1.1.2 (related to sub work)",
    )

    class Meta:
        ordering = ['sub_work', 'order', 'name']
        unique_together = [('sub_work', 'name')]

    def __str__(self):
        return f"{self.sub_work} → {self.name}"


# ---------- Unit price per woreda (City): per SubWork or SubSubWork ----------

class SubWorkUnitPrice(models.Model):
    """Unit price per SubWork or SubSubWork per City (woreda). Set by engineering team. Exactly one of sub_work or sub_sub_work must be set."""
    sub_work = models.ForeignKey(
        SubWork, on_delete=models.CASCADE, null=True, blank=True,
        help_text="Set when there is no sub-sub work; leave blank if sub_sub_work is set.",
    )
    sub_sub_work = models.ForeignKey(
        SubSubWork, on_delete=models.CASCADE, null=True, blank=True,
        help_text="Set for sub-sub work level; leave blank to use sub_work only.",
    )
    city = models.ForeignKey('loans.City', on_delete=models.CASCADE)
    unit_price = models.DecimalField(max_digits=20, decimal_places=2)
    effective_from = models.DateField(null=True, blank=True)
    effective_to = models.DateField(null=True, blank=True)

    class Meta:
        unique_together = [('city', 'sub_work', 'sub_sub_work')]
        verbose_name_plural = "SubWork / SubSubWork unit prices"

    def clean(self):
        from django.core.exceptions import ValidationError
        if bool(self.sub_work_id) == bool(self.sub_sub_work_id):
            raise ValidationError("Set exactly one of Sub work or Sub-sub work.")

    def __str__(self):
        if self.sub_sub_work_id:
            return f"{self.sub_sub_work.name} @ {self.city.name}: {self.unit_price}"
        return f"{self.sub_work} @ {self.city.name}: {self.unit_price}"


GPS_SOURCE_BLANK = ''
GPS_SOURCE_DEVICE = 'device'
GPS_SOURCE_MANUAL = 'manual'
GPS_SOURCE_MAP = 'map'
# Device GPS fix that the officer then dragged to the exact spot on the map.
GPS_SOURCE_ADJUSTED = 'adjusted'
GPS_SOURCES = (GPS_SOURCE_DEVICE, GPS_SOURCE_MANUAL, GPS_SOURCE_MAP, GPS_SOURCE_ADJUSTED)
GPS_SOURCE_CHOICES = [
    (GPS_SOURCE_BLANK, 'Not set'),
    (GPS_SOURCE_DEVICE, 'Device GPS'),
    (GPS_SOURCE_MANUAL, 'Typed latitude / longitude'),
    (GPS_SOURCE_MAP, 'Map pin'),
    (GPS_SOURCE_ADJUSTED, 'Device GPS, pin moved on map'),
]


# ---------- Building & valuation ----------

STRUCTURE_RC_FRAME = 'rc_frame'
STRUCTURE_MASONRY = 'masonry'
STRUCTURE_STEEL = 'steel'
STRUCTURE_WOOD_MUD = 'wood_mud'
STRUCTURE_OTHER = 'other'
STRUCTURE_CHOICES = [
    (STRUCTURE_RC_FRAME, 'Reinforced concrete frame'),
    (STRUCTURE_MASONRY, 'Block / stone masonry'),
    (STRUCTURE_STEEL, 'Steel frame / light structure'),
    (STRUCTURE_WOOD_MUD, 'Wood and mud (chika)'),
    (STRUCTURE_OTHER, 'Other'),
]
CONDITION_GOOD = 'good'
CONDITION_FAIR = 'fair'
CONDITION_POOR = 'poor'
CONDITION_CHOICES = [
    (CONDITION_GOOD, 'Good: well kept, no repairs needed'),
    (CONDITION_FAIR, 'Fair: minor repairs needed'),
    (CONDITION_POOR, 'Poor: major repairs needed'),
]
LOCATION_PRIME = 'prime'
LOCATION_GOOD = 'good'
LOCATION_AVERAGE = 'average'
LOCATION_REMOTE = 'remote'
LOCATION_CHOICES = [
    (LOCATION_PRIME, 'Prime: town centre, main road, business area'),
    (LOCATION_GOOD, 'Good: established area with services'),
    (LOCATION_AVERAGE, 'Average'),
    (LOCATION_REMOTE, 'Remote: outskirts, poor access, few buyers'),
]
MARKET_EVIDENCE_SALES = 'sales'
MARKET_EVIDENCE_RENT = 'rent'
MARKET_EVIDENCE_BROKER = 'broker'
MARKET_EVIDENCE_OTHER = 'other'
MARKET_EVIDENCE_CHOICES = [
    (MARKET_EVIDENCE_SALES, 'Recent sales of similar buildings nearby'),
    (MARKET_EVIDENCE_RENT, 'Rent the building earns or could earn'),
    (MARKET_EVIDENCE_BROKER, 'Broker / kebele estimate'),
    (MARKET_EVIDENCE_OTHER, 'Other'),
]


def default_building_useful_life():
    return {'rc_frame': 60, 'masonry': 50, 'steel': 40, 'wood_mud': 20, 'other': 40}


def default_building_condition_extra():
    return {'good': 0, 'fair': 10, 'poor': 25}


def default_building_location_factors():
    return {'prime': '1.15', 'good': '1.05', 'average': '1.00', 'remote': '0.85'}


class Building(models.Model):
    """One physical building under a loan request."""
    loan_request = models.ForeignKey('loans.LoanRequest', on_delete=models.CASCADE)
    name = models.CharField(max_length=255, help_text="Building label/name")
    construction_type = models.CharField(max_length=100, blank=True)
    floors = models.PositiveIntegerField(null=True, blank=True)
    # Location (woreda) for unit price lookup
    city = models.ForeignKey(
        'loans.City', on_delete=models.SET_NULL, null=True, blank=True,
        help_text="City/Woreda for unit price",
    )
    owner_name = models.CharField(
        max_length=255, blank=True,
        help_text='Registered owner. If pledged via POA, this is the grantor.',
    )
    title_or_parcel_ref = models.CharField(
        max_length=160, blank=True,
        help_text='Title deed, municipal, or certificate number.',
    )
    kebele_or_site = models.CharField(
        max_length=255, blank=True,
        help_text='Kebele / site description.',
    )
    site_gps_lat = models.DecimalField(
        max_digits=12, decimal_places=8, null=True, blank=True,
        help_text='GPS latitude captured at the building site.',
    )
    site_gps_lon = models.DecimalField(
        max_digits=12, decimal_places=8, null=True, blank=True,
        help_text='GPS longitude captured at the building site.',
    )
    site_gps_accuracy_m = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True,
        help_text='GPS accuracy in metres when site was marked.',
    )
    site_captured_at = models.DateTimeField(null=True, blank=True)
    site_gps_weak_acknowledged = models.BooleanField(
        default=False,
        help_text='Officer attested location when GPS was weak or unavailable.',
    )
    site_gps_attestation_note = models.TextField(
        blank=True,
        help_text='Officer explanation when GPS accuracy exceeds policy threshold.',
    )
    site_gps_source = models.CharField(
        max_length=16, choices=GPS_SOURCE_CHOICES, blank=True, default=GPS_SOURCE_BLANK,
        help_text='How site coordinates were recorded (device, typed lat/lon, or map).',
    )
    # Set only when the officer dragged a device GPS fix on the map (source 'adjusted').
    site_gps_device_lat = models.DecimalField(
        max_digits=12, decimal_places=8, null=True, blank=True,
        help_text='Device GPS latitude before the officer moved the map pin.',
    )
    site_gps_device_lon = models.DecimalField(
        max_digits=12, decimal_places=8, null=True, blank=True,
        help_text='Device GPS longitude before the officer moved the map pin.',
    )
    site_gps_pin_moved_m = models.DecimalField(
        max_digits=10, decimal_places=1, null=True, blank=True,
        help_text='How far the officer dragged the map pin from the device GPS fix (metres).',
    )
    # Current market value (collateral/building_value.py). The BOQ total is the cost to build new.
    structure_class = models.CharField(max_length=16, choices=STRUCTURE_CHOICES, blank=True)
    age_years = models.PositiveSmallIntegerField(
        null=True, blank=True, help_text='Years since the building was finished (as seen on the site visit).')
    condition = models.CharField(max_length=8, choices=CONDITION_CHOICES, blank=True)
    location_grade = models.CharField(max_length=8, choices=LOCATION_CHOICES, blank=True)
    annual_rent = models.DecimalField(
        max_digits=20, decimal_places=2, null=True, blank=True,
        help_text='Rent per year in ETB the building earns or could earn (optional).')
    market_value_entered = models.DecimalField(
        max_digits=20, decimal_places=2, null=True, blank=True,
        help_text='Market value from sales, rent or broker evidence; leave blank to use the calculated value.')
    market_evidence = models.CharField(max_length=8, choices=MARKET_EVIDENCE_CHOICES, blank=True)
    market_evidence_note = models.CharField(max_length=300, blank=True)
    market_valued_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    market_valued_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['loan_request', 'name']

    def __str__(self):
        return f"{self.name} ({self.loan_request.loan_request_id})"


class BuildingValuation(models.Model):
    """One valuation row per SubWork or SubSubWork per building. Quantity × Unit price = Total. Exactly one of sub_work or sub_sub_work must be set."""
    building = models.ForeignKey(Building, on_delete=models.CASCADE)
    sub_work = models.ForeignKey(
        SubWork, on_delete=models.CASCADE, null=True, blank=True,
        help_text="Set when there is no sub-sub work; leave blank if sub_sub_work is set.",
    )
    sub_sub_work = models.ForeignKey(
        SubSubWork, on_delete=models.CASCADE, null=True, blank=True,
        help_text="Set for sub-sub work level; leave blank to use sub_work only.",
    )
    quantity = models.DecimalField(max_digits=20, decimal_places=4, default=Decimal('0'))
    unit_price = models.DecimalField(max_digits=20, decimal_places=2, default=Decimal('0'))
    # Audit: who entered quantity / unit price (optional until roles are defined)
    quantity_entered_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='collateral_quantity_entries',
    )
    unit_price_entered_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='collateral_unit_price_entries',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = [('building', 'sub_work', 'sub_sub_work')]

    def clean(self):
        from django.core.exceptions import ValidationError
        if bool(self.sub_work_id) == bool(self.sub_sub_work_id):
            raise ValidationError("Set exactly one of Sub work or Sub-sub work.")

    @property
    def total(self):
        return (self.quantity or Decimal('0')) * (self.unit_price or Decimal('0'))

    def save(self, *args, **kwargs):
        # Could store total in DB for reporting; for now use property
        super().save(*args, **kwargs)

    def __str__(self):
        item = self.sub_sub_work if self.sub_sub_work_id else self.sub_work
        return f"{self.building.name}: {item} qty={self.quantity}"


class BuildingImage(models.Model):
    """Field photo for a building (mobile upload, optional GPS)."""
    PHOTO_FRONT = 'front'
    PHOTO_SIDE = 'side'
    PHOTO_REAR = 'rear'
    PHOTO_ROOF = 'roof'
    PHOTO_INTERIOR = 'interior'
    PHOTO_OTHER = 'other'
    PHOTO_TYPE_CHOICES = [
        (PHOTO_FRONT, 'Front / facade'),
        (PHOTO_SIDE, 'Side'),
        (PHOTO_REAR, 'Rear'),
        (PHOTO_ROOF, 'Roof'),
        (PHOTO_INTERIOR, 'Interior'),
        (PHOTO_OTHER, 'Other'),
    ]

    building = models.ForeignKey(Building, on_delete=models.CASCADE)
    image = models.ImageField(upload_to='collateral/building/%Y/%m/')
    caption = models.CharField(max_length=255, blank=True)
    photo_type = models.CharField(
        max_length=20, choices=PHOTO_TYPE_CHOICES, default=PHOTO_OTHER, blank=True,
    )
    captured_at = models.DateTimeField(
        null=True, blank=True,
        help_text='When the photo was taken (phone time; offline photos upload later).',
    )
    uploaded_at = models.DateTimeField(
        auto_now_add=True, null=True, blank=True,
        help_text='When the server received the photo.',
    )
    gps_lat = models.DecimalField(max_digits=12, decimal_places=8, null=True, blank=True)
    gps_lon = models.DecimalField(max_digits=12, decimal_places=8, null=True, blank=True)
    gps_accuracy_m = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True,
    )
    gps_weak_acknowledged = models.BooleanField(default=False)
    gps_attestation_note = models.TextField(blank=True)
    exif_gps_lat = models.DecimalField(max_digits=12, decimal_places=8, null=True, blank=True)
    exif_gps_lon = models.DecimalField(max_digits=12, decimal_places=8, null=True, blank=True)
    browser_vs_exif_distance_m = models.DecimalField(
        max_digits=12, decimal_places=1, null=True, blank=True,
        help_text='Distance between browser capture GPS and photo EXIF GPS (metres).',
    )
    # Photo checks (collateral/photo_integrity.py)
    image_sha256 = models.CharField(max_length=64, blank=True, default='', db_index=True)
    image_dhash = models.CharField(
        max_length=16, blank=True, default='', db_index=True,
        help_text='Picture fingerprint: near-identical photos share it even after resizing.',
    )
    taken_at = models.DateTimeField(
        null=True, blank=True,
        help_text='When the camera says the photo was taken (EXIF, else the file time).',
    )
    taken_at_source = models.CharField(max_length=10, blank=True, default='')
    reuse_matches = models.JSONField(
        default=list, blank=True,
        help_text='Photos on other loans that look the same as this one.',
    )
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
    )
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.building.name} image"


class LandValuation(models.Model):
    """Land value for a loan request (optional; one per loan)."""
    loan_request = models.OneToOneField(
        'loans.LoanRequest', on_delete=models.CASCADE, related_name='land_valuation',
    )
    land_size_sqm = models.DecimalField(max_digits=20, decimal_places=4, null=True, blank=True)
    unit_price_per_sqm = models.DecimalField(max_digits=20, decimal_places=2, null=True, blank=True)
    notes = models.TextField(blank=True)
    owner_name = models.CharField(
        max_length=255, blank=True,
        help_text='Registered owner. If pledged via POA, this is the grantor.',
    )
    title_or_parcel_ref = models.CharField(
        max_length=160, blank=True,
        help_text='Plot / parcel / holding / title deed number.',
    )
    kebele_or_site = models.CharField(
        max_length=255, blank=True,
        help_text='Kebele / site description.',
    )
    site_gps_lat = models.DecimalField(max_digits=12, decimal_places=8, null=True, blank=True)
    site_gps_lon = models.DecimalField(max_digits=12, decimal_places=8, null=True, blank=True)
    site_gps_accuracy_m = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    site_captured_at = models.DateTimeField(null=True, blank=True)
    site_gps_weak_acknowledged = models.BooleanField(default=False)
    site_gps_attestation_note = models.TextField(blank=True)
    site_gps_source = models.CharField(
        max_length=16, choices=GPS_SOURCE_CHOICES, blank=True, default=GPS_SOURCE_BLANK,
        help_text='How site coordinates were recorded (device, typed lat/lon, or map).',
    )
    # Set only when the officer dragged a device GPS fix on the map (source 'adjusted').
    site_gps_device_lat = models.DecimalField(
        max_digits=12, decimal_places=8, null=True, blank=True,
        help_text='Device GPS latitude before the officer moved the map pin.',
    )
    site_gps_device_lon = models.DecimalField(
        max_digits=12, decimal_places=8, null=True, blank=True,
        help_text='Device GPS longitude before the officer moved the map pin.',
    )
    site_gps_pin_moved_m = models.DecimalField(
        max_digits=10, decimal_places=1, null=True, blank=True,
        help_text='How far the officer dragged the map pin from the device GPS fix (metres).',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    @property
    def total_value(self):
        if self.land_size_sqm is None or self.unit_price_per_sqm is None:
            return None
        return self.land_size_sqm * self.unit_price_per_sqm

    def __str__(self):
        return f"Land {self.loan_request.loan_request_id}"


class LandValuationImage(models.Model):
    """Field photo for land collateral."""
    PHOTO_PLOT = 'plot'
    PHOTO_BOUNDARY = 'boundary'
    PHOTO_TITLE = 'title_deed'
    PHOTO_OTHER = 'other'
    PHOTO_TYPE_CHOICES = [
        (PHOTO_PLOT, 'Plot / overview'),
        (PHOTO_BOUNDARY, 'Boundary / corners'),
        (PHOTO_TITLE, 'Title / certificate'),
        (PHOTO_OTHER, 'Other'),
    ]

    land_valuation = models.ForeignKey(LandValuation, on_delete=models.CASCADE, related_name='images')
    image = models.ImageField(upload_to='collateral/land/%Y/%m/')
    caption = models.CharField(max_length=255, blank=True)
    photo_type = models.CharField(max_length=20, choices=PHOTO_TYPE_CHOICES, default=PHOTO_OTHER, blank=True)
    captured_at = models.DateTimeField(
        null=True, blank=True,
        help_text='When the photo was taken (phone time; offline photos upload later).',
    )
    uploaded_at = models.DateTimeField(
        auto_now_add=True, null=True, blank=True,
        help_text='When the server received the photo.',
    )
    gps_lat = models.DecimalField(max_digits=12, decimal_places=8, null=True, blank=True)
    gps_lon = models.DecimalField(max_digits=12, decimal_places=8, null=True, blank=True)
    gps_accuracy_m = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    gps_weak_acknowledged = models.BooleanField(default=False)
    gps_attestation_note = models.TextField(blank=True)
    exif_gps_lat = models.DecimalField(max_digits=12, decimal_places=8, null=True, blank=True)
    exif_gps_lon = models.DecimalField(max_digits=12, decimal_places=8, null=True, blank=True)
    browser_vs_exif_distance_m = models.DecimalField(
        max_digits=12, decimal_places=1, null=True, blank=True,
        help_text='Distance between browser capture GPS and photo EXIF GPS (metres).',
    )
    # Photo checks (collateral/photo_integrity.py)
    image_sha256 = models.CharField(max_length=64, blank=True, default='', db_index=True)
    image_dhash = models.CharField(
        max_length=16, blank=True, default='', db_index=True,
        help_text='Picture fingerprint: near-identical photos share it even after resizing.',
    )
    taken_at = models.DateTimeField(
        null=True, blank=True,
        help_text='When the camera says the photo was taken (EXIF, else the file time).',
    )
    taken_at_source = models.CharField(max_length=10, blank=True, default='')
    reuse_matches = models.JSONField(
        default=list, blank=True,
        help_text='Photos on other loans that look the same as this one.',
    )
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
    )
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"Land photo {self.land_valuation_id}"


# ---------- Other collateral types (Vehicle, Machinery, Equipment, etc.) ----------

class OtherCollateralItem(models.Model):
    """
    Simple collateral item for non-building types (vehicle, machinery, equipment, etc.).
    One or more items per loan; each has name/description and estimated value.
    """
    CONDITION_EXCELLENT = 'excellent'
    CONDITION_GOOD = 'good'
    CONDITION_FAIR = 'fair'
    CONDITION_POOR = 'poor'
    CONDITION_CHOICES = [
        (CONDITION_EXCELLENT, 'Excellent'),
        (CONDITION_GOOD, 'Good'),
        (CONDITION_FAIR, 'Fair'),
        (CONDITION_POOR, 'Poor'),
    ]

    loan_request = models.ForeignKey(
        'loans.LoanRequest', on_delete=models.CASCADE, related_name='other_collateral_items',
    )
    name = models.CharField(max_length=255, help_text="e.g. Toyota Pickup, Tractor, Machinery")
    estimated_value = models.DecimalField(max_digits=20, decimal_places=2, default=Decimal('0'))
    plate_number = models.CharField(max_length=50, blank=True, help_text='Plate / registration number.')
    chassis_vin = models.CharField(max_length=80, blank=True, help_text='Chassis or VIN.')
    year_made = models.PositiveSmallIntegerField(null=True, blank=True)
    make_model = models.CharField(max_length=255, blank=True)
    odometer_or_hours = models.CharField(
        max_length=50, blank=True, help_text='Odometer (km) or operating hours.',
    )
    condition_grade = models.CharField(max_length=20, choices=CONDITION_CHOICES, blank=True)
    notes = models.TextField(blank=True)
    owner_name = models.CharField(
        max_length=255, blank=True,
        help_text='Registered owner. If pledged via POA, this is the grantor.',
    )
    title_or_parcel_ref = models.CharField(
        max_length=160, blank=True,
        help_text='Libre / logbook / registration certificate number.',
    )
    kebele_or_site = models.CharField(
        max_length=255, blank=True,
        help_text='Yard / kebele / where the asset is kept.',
    )
    site_gps_lat = models.DecimalField(max_digits=12, decimal_places=8, null=True, blank=True)
    site_gps_lon = models.DecimalField(max_digits=12, decimal_places=8, null=True, blank=True)
    site_gps_accuracy_m = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    site_captured_at = models.DateTimeField(null=True, blank=True)
    site_gps_weak_acknowledged = models.BooleanField(default=False)
    site_gps_attestation_note = models.TextField(blank=True)
    site_gps_source = models.CharField(
        max_length=16, choices=GPS_SOURCE_CHOICES, blank=True, default=GPS_SOURCE_BLANK,
        help_text='How site coordinates were recorded (device, typed lat/lon, or map).',
    )
    # Set only when the officer dragged a device GPS fix on the map (source 'adjusted').
    site_gps_device_lat = models.DecimalField(
        max_digits=12, decimal_places=8, null=True, blank=True,
        help_text='Device GPS latitude before the officer moved the map pin.',
    )
    site_gps_device_lon = models.DecimalField(
        max_digits=12, decimal_places=8, null=True, blank=True,
        help_text='Device GPS longitude before the officer moved the map pin.',
    )
    site_gps_pin_moved_m = models.DecimalField(
        max_digits=10, decimal_places=1, null=True, blank=True,
        help_text='How far the officer dragged the map pin from the device GPS fix (metres).',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['loan_request', 'name']

    def __str__(self):
        return f"{self.name} – {self.loan_request.loan_request_id}"


class OtherCollateralItemImage(models.Model):
    """Field photo for vehicle / machinery / equipment collateral."""
    PHOTO_PLATE = 'plate'
    PHOTO_ASSET = 'asset'
    PHOTO_SERIAL = 'serial_label'
    PHOTO_OTHER = 'other'
    PHOTO_TYPE_CHOICES = [
        (PHOTO_PLATE, 'Plate / registration'),
        (PHOTO_ASSET, 'Full asset'),
        (PHOTO_SERIAL, 'Serial / chassis label'),
        (PHOTO_OTHER, 'Other'),
    ]

    item = models.ForeignKey(OtherCollateralItem, on_delete=models.CASCADE, related_name='images')
    image = models.ImageField(upload_to='collateral/other/%Y/%m/')
    caption = models.CharField(max_length=255, blank=True)
    photo_type = models.CharField(max_length=20, choices=PHOTO_TYPE_CHOICES, default=PHOTO_OTHER, blank=True)
    captured_at = models.DateTimeField(
        null=True, blank=True,
        help_text='When the photo was taken (phone time; offline photos upload later).',
    )
    uploaded_at = models.DateTimeField(
        auto_now_add=True, null=True, blank=True,
        help_text='When the server received the photo.',
    )
    gps_lat = models.DecimalField(max_digits=12, decimal_places=8, null=True, blank=True)
    gps_lon = models.DecimalField(max_digits=12, decimal_places=8, null=True, blank=True)
    gps_accuracy_m = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    gps_weak_acknowledged = models.BooleanField(default=False)
    gps_attestation_note = models.TextField(blank=True)
    exif_gps_lat = models.DecimalField(max_digits=12, decimal_places=8, null=True, blank=True)
    exif_gps_lon = models.DecimalField(max_digits=12, decimal_places=8, null=True, blank=True)
    browser_vs_exif_distance_m = models.DecimalField(
        max_digits=12, decimal_places=1, null=True, blank=True,
        help_text='Distance between browser capture GPS and photo EXIF GPS (metres).',
    )
    # Photo checks (collateral/photo_integrity.py)
    image_sha256 = models.CharField(max_length=64, blank=True, default='', db_index=True)
    image_dhash = models.CharField(
        max_length=16, blank=True, default='', db_index=True,
        help_text='Picture fingerprint: near-identical photos share it even after resizing.',
    )
    taken_at = models.DateTimeField(
        null=True, blank=True,
        help_text='When the camera says the photo was taken (EXIF, else the file time).',
    )
    taken_at_source = models.CharField(max_length=10, blank=True, default='')
    reuse_matches = models.JSONField(
        default=list, blank=True,
        help_text='Photos on other loans that look the same as this one.',
    )
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
    )
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.item.name} photo"


class CollateralFieldAuditLog(models.Model):
    """
    Immutable audit trail for on-site collateral actions.
    Supports supervisory review and future AI / provenance analysis.
    """
    EVT_SITE_GPS = 'site_gps_marked'
    EVT_PHOTO_UPLOADED = 'photo_uploaded'
    EVT_PHOTO_DELETED = 'photo_deleted'
    EVT_BOQ_SAVED = 'boq_saved'
    EVT_VALUATION_EDITED = 'valuation_edited'
    EVT_VALUATION_DELETED = 'valuation_deleted'
    EVT_COLLATERAL_SUBMITTED = 'collateral_submitted'
    EVT_WEAK_GPS_ATTESTED = 'weak_gps_attested'
    EVT_UNLOCK_REQUESTED = 'unlock_requested'
    EVT_UNLOCK_APPROVED = 'unlock_approved'
    EVT_UNLOCK_REJECTED = 'unlock_rejected'
    EVT_ENGINEERING_APPROVED = 'engineering_approved'
    EVT_ENGINEERING_RETURNED = 'engineering_returned'
    EVT_DOSSIER_EXPORTED = 'dossier_exported'
    EVENT_CHOICES = [
        (EVT_SITE_GPS, 'Site GPS marked'),
        (EVT_PHOTO_UPLOADED, 'Photo uploaded'),
        (EVT_PHOTO_DELETED, 'Photo deleted'),
        (EVT_BOQ_SAVED, 'BOQ quantities saved'),
        (EVT_VALUATION_EDITED, 'Valuation row edited'),
        (EVT_VALUATION_DELETED, 'Valuation row deleted'),
        (EVT_COLLATERAL_SUBMITTED, 'Collateral submitted'),
        (EVT_WEAK_GPS_ATTESTED, 'Weak GPS attested'),
        (EVT_UNLOCK_REQUESTED, 'Unlock requested'),
        (EVT_UNLOCK_APPROVED, 'Unlock approved'),
        (EVT_UNLOCK_REJECTED, 'Unlock rejected'),
        (EVT_ENGINEERING_APPROVED, 'Engineering approved'),
        (EVT_ENGINEERING_RETURNED, 'Engineering returned'),
        (EVT_DOSSIER_EXPORTED, 'Dossier exported'),
        # After disbursement
        ('insurance_recorded', 'Insurance recorded'),
        ('insurance_removed', 'Insurance removed'),
        ('revaluation_requested', 'Revaluation requested'),
        ('revaluation_assigned', 'Revaluation assigned'),
        ('revaluation_submitted', 'Revaluation submitted'),
        ('revaluation_approved', 'Revaluation approved'),
        ('revaluation_returned', 'Revaluation returned'),
        ('revaluation_cancelled', 'Revaluation cancelled'),
        ('cbs_balance_recorded', 'CBS balance recorded'),
        ('loan_repaid_confirmed', 'Loan confirmed repaid'),
        ('release_requested', 'Collateral release requested'),
        ('release_approved', 'Collateral released'),
        ('release_rejected', 'Collateral release refused'),
        ('collateral_foreclosed', 'Collateral taken by the bank'),
        ('building_market_value', 'Building market value saved'),
    ]

    loan_request = models.ForeignKey(
        'loans.LoanRequest', on_delete=models.CASCADE, related_name='collateral_audit_logs',
    )
    event_type = models.CharField(max_length=40, choices=EVENT_CHOICES)
    subject_type = models.CharField(max_length=40, blank=True)
    subject_id = models.PositiveIntegerField(null=True, blank=True)
    payload = models.JSONField(default=dict, blank=True)
    performed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='collateral_audit_events',
    )
    performed_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-performed_at']
        verbose_name = 'Collateral field audit log'
        verbose_name_plural = 'Collateral field audit logs'

    def __str__(self):
        return f'{self.event_type} — {self.loan_request_id} @ {self.performed_at}'


def default_insurance_required_for():
    return ['building', 'movable']


class CollateralPolicyConfig(models.Model):
    """
    Bank-wide collateral field-work policy. Single row (superadmin settings).
    """
    min_images_per_building = models.PositiveSmallIntegerField(default=5)
    min_images_per_land = models.PositiveSmallIntegerField(default=3)
    min_images_per_other_item = models.PositiveSmallIntegerField(default=3)
    gps_accuracy_weak_threshold_m = models.PositiveIntegerField(
        default=100,
        help_text='Above this GPS accuracy (metres), officer attestation is required.',
    )
    photo_max_distance_from_site_m = models.PositiveIntegerField(
        default=200,
        help_text='Flag photos farther than this from registered site GPS.',
    )
    block_submit_on_far_photos = models.BooleanField(
        default=False,
        help_text='If enabled, photos beyond max distance block collateral submit.',
    )
    block_submit_on_missing_photo_gps = models.BooleanField(
        default=False,
        help_text='If enabled, photos without GPS block collateral submit.',
    )
    min_coverage_ratio = models.DecimalField(
        max_digits=6, decimal_places=4, default=1.0,
        help_text='Minimum collateral value ÷ loan amount (1.0 = 100%). Blocks submit if below.',
    )
    flag_coverage_below_ratio = models.DecimalField(
        max_digits=6, decimal_places=4, default=1.0,
        help_text='Advisory warning when coverage is below this ratio.',
    )
    declared_address_max_distance_from_site_m = models.PositiveIntegerField(
        default=3000,
        help_text='Flag when geocoded declared address is farther than this from field site GPS.',
    )
    block_submit_on_declared_address_mismatch = models.BooleanField(
        default=False,
        help_text='If enabled, large declared-address vs site GPS gap blocks collateral submit.',
    )
    require_movable_photo_types = models.BooleanField(
        default=True,
        help_text='Require plate, full asset, and chassis/serial photos for vehicle/machinery items.',
    )
    exif_gps_mismatch_warn_m = models.PositiveIntegerField(
        default=200,
        help_text='Warn when photo EXIF GPS differs from browser GPS by more than this (metres).',
    )
    block_submit_on_exif_gps_mismatch = models.BooleanField(
        default=False,
        help_text='If enabled, large EXIF vs browser GPS mismatch blocks collateral submit.',
    )
    group_min_coverage_ratio = models.DecimalField(
        max_digits=6, decimal_places=4, default=Decimal('1.0'),
        help_text='Group loans: total cover ÷ total group amount below this ratio flags the group (1.0 = 100%).',
    )
    group_count_savings = models.BooleanField(
        default=True,
        help_text='Group loans: count members’ compulsory savings as part of the group’s cover.',
    )
    photo_max_age_days = models.PositiveSmallIntegerField(
        default=3,
        help_text='Flag photos the camera took more than this many days before the site visit.',
    )
    block_submit_on_old_photos = models.BooleanField(
        default=False,
        help_text='If enabled, photos older than the limit block collateral submit.',
    )
    block_submit_on_reused_photos = models.BooleanField(
        default=False,
        help_text='If enabled, a photo that matches one on another loan blocks collateral submit.',
    )
    valuation_override_tolerance_pct = models.PositiveSmallIntegerField(
        default=15,
        help_text='Officer must give a reason when the accepted value differs from the suggestion by more than this %.',
    )
    # After disbursement (collateral/aftercare.py)
    expiry_alert_days = models.PositiveSmallIntegerField(
        default=30,
        help_text='Alert this many days before an insurance policy or restriction paper expires.',
    )
    insurance_required_for = models.JSONField(
        default=default_insurance_required_for, blank=True,
        help_text='Asset kinds that must carry insurance after disbursement (building, land, movable, livestock).',
    )
    revaluation_years_building = models.PositiveSmallIntegerField(
        default=3, help_text='Revalue buildings this many years after the last valuation (0 = never by timer).',
    )
    revaluation_years_land = models.PositiveSmallIntegerField(
        default=3, help_text='Revalue land this many years after the last valuation (0 = never by timer).',
    )
    revaluation_years_movable = models.PositiveSmallIntegerField(
        default=1, help_text='Revalue vehicles and machinery this many years after the last valuation (0 = never).',
    )
    revaluation_years_livestock = models.PositiveSmallIntegerField(
        default=1, help_text='Revalue livestock this many years after the last valuation (0 = never by timer).',
    )
    watchlist_on_collateral_alert = models.BooleanField(
        default=True,
        help_text='Put the loan on the watchlist when coverage falls below the minimum or a paper has expired.',
    )
    # Building market value (collateral/building_value.py)
    BASIS_COST_NEW = 'cost_new'
    BASIS_MARKET = 'market'
    BASIS_FORCED_SALE = 'forced_sale'
    BASIS_CHOICES = [
        (BASIS_MARKET, 'Current market value'),
        (BASIS_FORCED_SALE, 'Forced-sale value'),
        (BASIS_COST_NEW, 'Cost to build new (BOQ total)'),
    ]
    building_value_basis = models.CharField(
        max_length=12, choices=BASIS_CHOICES, default=BASIS_MARKET,
        help_text='Which building value counts toward loan coverage.',
    )
    building_forced_sale_pct = models.PositiveSmallIntegerField(
        default=70, help_text='Forced-sale value as % of market value (a quick sale by the bank).')
    building_max_depreciation_pct = models.PositiveSmallIntegerField(
        default=70, help_text='Depreciation never takes more than this % off the cost to build new.')
    building_useful_life = models.JSONField(
        default=default_building_useful_life, blank=True, help_text='Useful life in years by structure type.')
    building_condition_extra = models.JSONField(
        default=default_building_condition_extra, blank=True,
        help_text='Extra depreciation points by condition.')
    building_location_factors = models.JSONField(
        default=default_building_location_factors, blank=True, help_text='Multiplier by location grade.')
    building_rent_years = models.DecimalField(
        max_digits=6, decimal_places=2, default=Decimal('10'),
        help_text='Value from rent = rent per year × this many years (10 = a 10% yield).')
    building_market_flag_unassessed = models.BooleanField(
        default=True, help_text='Warn on coverage when a building has no age or condition recorded.')
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Collateral policy config'
        verbose_name_plural = 'Collateral policy config'

    def __str__(self):
        return 'Collateral field-work policy'

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        from collateral.policy import clear_policy_cache
        clear_policy_cache()


class CollateralUnlockRequest(models.Model):
    """Supervisor-approved unlock after collateral submit (corrections workflow)."""
    STATUS_PENDING = 'pending'
    STATUS_APPROVED = 'approved'
    STATUS_REJECTED = 'rejected'
    STATUS_CHOICES = [
        (STATUS_PENDING, 'Pending review'),
        (STATUS_APPROVED, 'Approved'),
        (STATUS_REJECTED, 'Rejected'),
    ]

    loan_request = models.ForeignKey(
        'loans.LoanRequest', on_delete=models.CASCADE, related_name='collateral_unlock_requests',
    )
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True,
        related_name='collateral_unlock_requests',
    )
    requested_at = models.DateTimeField(auto_now_add=True)
    reason = models.TextField(help_text='Why collateral must be corrected.')
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=STATUS_PENDING)
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='collateral_unlock_reviews',
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)
    review_note = models.TextField(blank=True)
    previous_submitted_at = models.DateTimeField(null=True, blank=True)
    previous_submitted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='+',
    )

    class Meta:
        ordering = ['-requested_at']

    def __str__(self):
        return f'Unlock {self.loan_request_id} ({self.status})'


# ---------- Livestock ----------

LIVESTOCK_SPECIES = {
    # key: (label, prime age from, prime age to, yearly decline after prime)
    'ox': ('Ox (draught)', Decimal('3'), Decimal('8'), Decimal('0.10')),
    'cow': ('Cow', Decimal('3'), Decimal('8'), Decimal('0.10')),
    'bull': ('Bull', Decimal('3'), Decimal('7'), Decimal('0.10')),
    'heifer': ('Heifer / young cattle', Decimal('1.5'), Decimal('4'), Decimal('0.10')),
    'camel': ('Camel', Decimal('5'), Decimal('15'), Decimal('0.08')),
    'sheep': ('Sheep', Decimal('1'), Decimal('5'), Decimal('0.15')),
    'goat': ('Goat', Decimal('1'), Decimal('5'), Decimal('0.15')),
    'donkey': ('Donkey', Decimal('3'), Decimal('12'), Decimal('0.08')),
    'horse': ('Horse', Decimal('4'), Decimal('12'), Decimal('0.08')),
    'mule': ('Mule', Decimal('3'), Decimal('15'), Decimal('0.08')),
    'poultry': ('Poultry (birds)', Decimal('0.5'), Decimal('2'), Decimal('0.30')),
    'beehive': ('Beehive (colony)', Decimal('0'), Decimal('99'), Decimal('0')),
}
LIVESTOCK_SPECIES_CHOICES = [(k, v[0]) for k, v in LIVESTOCK_SPECIES.items()]
LIVESTOCK_CONDITION_FACTORS = {
    'good': Decimal('1.00'),
    'fair': Decimal('0.85'),
    'poor': Decimal('0.65'),
}
LIVESTOCK_CONDITION_CHOICES = [
    ('good', 'Good (healthy, well fed)'),
    ('fair', 'Fair'),
    ('poor', 'Poor (thin, sick or injured)'),
]
LIVESTOCK_MIN_AGE_FACTOR = Decimal('0.30')


def livestock_age_factor(species: str, age_years) -> Decimal:
    """1.0 in prime age; young animals ramp up from 0.6; old animals lose a share per year (floor 0.30)."""
    spec = LIVESTOCK_SPECIES.get(species)
    if spec is None or age_years is None:
        return Decimal('1.00')
    _label, prime_from, prime_to, decline = spec
    age = Decimal(str(age_years))
    if age < prime_from and prime_from > 0:
        factor = Decimal('0.60') + Decimal('0.40') * (age / prime_from)
    elif age <= prime_to:
        factor = Decimal('1.00')
    else:
        factor = Decimal('1.00') - decline * (age - prime_to)
    return max(LIVESTOCK_MIN_AGE_FACTOR, min(Decimal('1.00'), factor)).quantize(Decimal('0.01'))


class LivestockCollateral(models.Model):
    """Animals pledged as collateral: species × head count, priced per head and adjusted for age and condition."""

    loan_request = models.ForeignKey(
        'loans.LoanRequest', on_delete=models.CASCADE, related_name='livestock_items',
    )
    species = models.CharField(max_length=20, choices=LIVESTOCK_SPECIES_CHOICES)
    head_count = models.PositiveIntegerField(default=1)
    average_age_years = models.DecimalField(
        max_digits=4, decimal_places=1, null=True, blank=True,
        help_text='Average age of the animals in years.',
    )
    condition = models.CharField(max_length=10, choices=LIVESTOCK_CONDITION_CHOICES, default='good')
    unit_price_etb = models.DecimalField(
        'Price per head (ETB)', max_digits=14, decimal_places=2, default=Decimal('0'),
        help_text='Local market price for one healthy adult animal.',
    )
    age_factor = models.DecimalField(max_digits=4, decimal_places=2, default=Decimal('1.00'))
    condition_factor = models.DecimalField(max_digits=4, decimal_places=2, default=Decimal('1.00'))
    computed_value = models.DecimalField(
        max_digits=20, decimal_places=2, default=Decimal('0'),
        help_text='Head count × price × age factor × condition factor.',
    )
    estimated_value = models.DecimalField(
        'Accepted value (ETB)', max_digits=20, decimal_places=2, default=Decimal('0'),
        help_text='Value used for cover. Defaults to the computed value; the officer may change it.',
    )
    override_reason = models.CharField(max_length=300, blank=True)
    identification = models.CharField(
        max_length=255, blank=True, help_text='Ear tags, brands or other marks.',
    )
    owner_name = models.CharField(max_length=255, blank=True)
    kebele_or_site = models.CharField(max_length=255, blank=True, help_text='Where the animals are kept.')
    notes = models.TextField(blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['loan_request', 'species', 'id']

    def __str__(self):
        return f'{self.head_count} × {self.get_species_display()} ({self.loan_request.loan_request_id})'

    def compute(self) -> Decimal:
        """Refresh factors and computed_value from the inputs (does not save)."""
        self.age_factor = livestock_age_factor(self.species, self.average_age_years)
        self.condition_factor = LIVESTOCK_CONDITION_FACTORS.get(self.condition, Decimal('1.00'))
        value = (
            Decimal(self.head_count or 0) * (self.unit_price_etb or Decimal('0'))
            * self.age_factor * self.condition_factor
        )
        self.computed_value = value.quantize(Decimal('0.01'))
        return self.computed_value


# ---------- Valuation methodology audit ----------

class CollateralValuationRecord(models.Model):
    """How an accepted collateral value was reached: inputs, suggestion sources and the final number."""

    ASSET_LAND = 'land'
    ASSET_BUILDING = 'building'
    ASSET_LIVESTOCK = 'livestock'
    ASSET_MOVABLE = 'movable'
    ASSET_BUILDING_VALUE = 'building_value'
    ASSET_CHOICES = [
        (ASSET_LAND, 'Land'),
        (ASSET_BUILDING, 'Building (BOQ row)'),
        (ASSET_BUILDING_VALUE, 'Building market value'),
        (ASSET_LIVESTOCK, 'Livestock'),
        (ASSET_MOVABLE, 'Vehicle / machinery'),
    ]
    SOURCE_BAND = 'band'
    SOURCE_COMPS = 'comps'
    SOURCE_CATALOG = 'catalog'
    SOURCE_COST = 'cost'
    SOURCE_NONE = 'none'
    SOURCE_CHOICES = [
        (SOURCE_COST, 'Depreciated cost × location'),
        (SOURCE_BAND, 'Market price band'),
        (SOURCE_COMPS, 'Past valuations (comparables)'),
        (SOURCE_CATALOG, 'Engineering unit-price catalog'),
        (SOURCE_NONE, 'No suggestion available'),
    ]

    loan_request = models.ForeignKey(
        'loans.LoanRequest', on_delete=models.CASCADE, related_name='collateral_valuation_records',
    )
    asset_type = models.CharField(max_length=20, choices=ASSET_CHOICES, db_index=True)
    asset_id = models.PositiveIntegerField(null=True, blank=True)
    asset_label = models.CharField(max_length=255, blank=True)
    formula_version = models.CharField(max_length=80)
    inputs = models.JSONField(default=dict, blank=True)
    suggestion_source = models.CharField(max_length=10, choices=SOURCE_CHOICES, default=SOURCE_NONE)
    market_band_ids = models.JSONField(default=list, blank=True)
    comparable_ids = models.JSONField(default=list, blank=True)
    # Copies of the band figures and past values used, kept because bands are rebuilt
    # (new ids) whenever market prices refresh and past valuations can be edited.
    price_references = models.JSONField(default=dict, blank=True)
    suggestion_note = models.CharField(max_length=300, blank=True)
    suggested_value = models.DecimalField(max_digits=20, decimal_places=2, null=True, blank=True)
    final_value = models.DecimalField(max_digits=20, decimal_places=2)
    override_reason = models.CharField(max_length=300, blank=True)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+',
    )
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ['-created_at', '-id']
        indexes = [models.Index(fields=['loan_request', 'asset_type', 'asset_id'])]

    def __str__(self):
        return f'{self.get_asset_type_display()} {self.asset_label} = {self.final_value}'

    @property
    def differs_from_suggestion_pct(self):
        if not self.suggested_value:
            return None
        return ((self.final_value - self.suggested_value) * 100 / self.suggested_value).quantize(Decimal('0.1'))


# ---------- After disbursement (collateral/aftercare.py) ----------

AFTERCARE_ASSET_BUILDING = 'building'
AFTERCARE_ASSET_LAND = 'land'
AFTERCARE_ASSET_MOVABLE = 'movable'
AFTERCARE_ASSET_LIVESTOCK = 'livestock'
AFTERCARE_ASSET_CHOICES = [
    (AFTERCARE_ASSET_BUILDING, 'Building'),
    (AFTERCARE_ASSET_LAND, 'Land'),
    (AFTERCARE_ASSET_MOVABLE, 'Vehicle / machinery'),
    (AFTERCARE_ASSET_LIVESTOCK, 'Livestock'),
]


class CollateralAftercare(models.Model):
    """Collateral of a disbursed loan: balance, repaid confirmation, release and foreclosure."""

    STATUS_PLEDGED = 'pledged'
    STATUS_RELEASE_REQUESTED = 'release_requested'
    STATUS_RELEASED = 'released'
    STATUS_FORECLOSED = 'foreclosed'
    STATUS_CHOICES = [
        (STATUS_PLEDGED, 'Pledged'),
        (STATUS_RELEASE_REQUESTED, 'Release requested'),
        (STATUS_RELEASED, 'Released'),
        (STATUS_FORECLOSED, 'Taken by the bank'),
    ]

    loan_request = models.OneToOneField(
        'loans.LoanRequest', on_delete=models.CASCADE, related_name='collateral_aftercare',
    )
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=STATUS_PLEDGED, db_index=True)

    # Balance entered from CBS (the hub does not hold the ledger).
    cbs_balance = models.DecimalField(max_digits=20, decimal_places=2, null=True, blank=True)
    cbs_balance_as_of = models.DateField(null=True, blank=True)
    cbs_balance_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+',
    )

    # Loan fully repaid, confirmed by Finance from CBS.
    repaid_on = models.DateField(null=True, blank=True)
    repaid_cbs_reference = models.CharField(max_length=80, blank=True)
    repaid_confirmed_at = models.DateTimeField(null=True, blank=True)
    repaid_confirmed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+',
    )

    # Release of the collateral after repayment.
    release_requested_at = models.DateTimeField(null=True, blank=True)
    release_requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+',
    )
    release_request_note = models.TextField(blank=True)
    release_recipient = models.CharField(max_length=200, blank=True)
    release_decided_at = models.DateTimeField(null=True, blank=True)
    release_decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+',
    )
    release_decision_note = models.TextField(blank=True)
    released_at = models.DateTimeField(null=True, blank=True)
    release_letter_ref = models.CharField(max_length=120, blank=True)
    release_letter = models.FileField(upload_to='collateral/release/%Y/%m/', blank=True)

    # Collateral taken by the bank (written-off or non-performing loans).
    foreclosed_on = models.DateField(null=True, blank=True)
    foreclosed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+',
    )
    foreclosure_note = models.TextField(blank=True)

    # Kept up to date by the hourly check and after each change, for the monitoring desk filter.
    needs_attention = models.BooleanField(default=False, db_index=True)
    attention_reasons = models.JSONField(default=list, blank=True)
    coverage_ratio = models.DecimalField(max_digits=8, decimal_places=4, null=True, blank=True)
    checked_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Collateral after disbursement'
        verbose_name_plural = 'Collateral after disbursement'

    def __str__(self):
        return f'Collateral aftercare {self.loan_request_id} ({self.status})'

    @property
    def is_repaid(self):
        return bool(self.repaid_confirmed_at)


class CollateralInsurancePolicy(models.Model):
    """Insurance on one pledged asset."""

    loan_request = models.ForeignKey(
        'loans.LoanRequest', on_delete=models.CASCADE, related_name='collateral_insurance_policies',
    )
    asset_type = models.CharField(max_length=20, choices=AFTERCARE_ASSET_CHOICES)
    asset_id = models.PositiveIntegerField()
    asset_label = models.CharField(max_length=255, blank=True)
    insurer = models.CharField(max_length=160)
    policy_number = models.CharField(max_length=80)
    insured_amount = models.DecimalField(max_digits=20, decimal_places=2, null=True, blank=True)
    start_date = models.DateField(null=True, blank=True)
    end_date = models.DateField()
    file = models.FileField(upload_to='collateral/insurance/%Y/%m/', blank=True)
    notes = models.TextField(blank=True)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-end_date', '-id']
        indexes = [models.Index(fields=['loan_request', 'asset_type', 'asset_id'])]

    def __str__(self):
        return f'{self.insurer} {self.policy_number} (to {self.end_date})'


class CollateralRevaluation(models.Model):
    """A fresh valuation of a disbursed loan's collateral. The original valuation is never changed."""

    REASON_SCHEDULED = 'scheduled'
    REASON_WORKOUT = 'workout'
    REASON_REQUEST = 'request'
    REASON_COVERAGE = 'coverage'
    REASON_CHOICES = [
        (REASON_SCHEDULED, 'Due by the revaluation timer'),
        (REASON_WORKOUT, 'Workout / restructure'),
        (REASON_REQUEST, 'Asked for by staff'),
        (REASON_COVERAGE, 'Coverage below the minimum'),
    ]
    STATUS_REQUESTED = 'requested'
    STATUS_ASSIGNED = 'assigned'
    STATUS_SUBMITTED = 'submitted'
    STATUS_APPROVED = 'approved'
    STATUS_RETURNED = 'returned'
    STATUS_CANCELLED = 'cancelled'
    STATUS_CHOICES = [
        (STATUS_REQUESTED, 'Waiting for an engineer'),
        (STATUS_ASSIGNED, 'Engineer working'),
        (STATUS_SUBMITTED, 'Waiting for Engineering Head'),
        (STATUS_APPROVED, 'Approved'),
        (STATUS_RETURNED, 'Returned to engineer'),
        (STATUS_CANCELLED, 'Cancelled'),
    ]
    OPEN_STATUSES = (STATUS_REQUESTED, STATUS_ASSIGNED, STATUS_SUBMITTED, STATUS_RETURNED)

    loan_request = models.ForeignKey(
        'loans.LoanRequest', on_delete=models.CASCADE, related_name='collateral_revaluations',
    )
    reason = models.CharField(max_length=20, choices=REASON_CHOICES, default=REASON_REQUEST)
    reason_note = models.TextField(blank=True)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=STATUS_REQUESTED, db_index=True)
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+',
    )
    requested_at = models.DateTimeField(auto_now_add=True)
    assigned_engineer = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='collateral_revaluations_assigned',
    )
    assigned_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+',
    )
    assigned_at = models.DateTimeField(null=True, blank=True)
    submitted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+',
    )
    submitted_at = models.DateTimeField(null=True, blank=True)
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+',
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)
    review_note = models.TextField(blank=True)
    value_before = models.DecimalField(max_digits=20, decimal_places=2, default=Decimal('0'))
    value_after = models.DecimalField(max_digits=20, decimal_places=2, null=True, blank=True)

    class Meta:
        ordering = ['-requested_at', '-id']

    def __str__(self):
        return f'Revaluation {self.loan_request_id} ({self.status})'

    @property
    def is_open(self):
        return self.status in self.OPEN_STATUSES


class CollateralRevaluationLine(models.Model):
    """New value for one asset in a revaluation."""

    METHOD_SITE_VISIT = 'site_visit'
    METHOD_MARKET = 'market_comparison'
    METHOD_DEPRECIATION = 'depreciation'
    METHOD_OTHER = 'other'
    METHOD_CHOICES = [
        (METHOD_SITE_VISIT, 'Site inspection'),
        (METHOD_MARKET, 'Market comparison'),
        (METHOD_DEPRECIATION, 'Depreciation of the earlier value'),
        (METHOD_OTHER, 'Other (explain)'),
    ]

    revaluation = models.ForeignKey(CollateralRevaluation, on_delete=models.CASCADE, related_name='lines')
    asset_type = models.CharField(max_length=20, choices=AFTERCARE_ASSET_CHOICES)
    asset_id = models.PositiveIntegerField()
    asset_label = models.CharField(max_length=255, blank=True)
    previous_value = models.DecimalField(max_digits=20, decimal_places=2, default=Decimal('0'))
    new_value = models.DecimalField(max_digits=20, decimal_places=2, null=True, blank=True)
    method = models.CharField(max_length=20, choices=METHOD_CHOICES, blank=True)
    note = models.TextField(blank=True, help_text='Condition of the asset and why the value changed.')
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['asset_type', 'asset_id']
        constraints = [
            models.UniqueConstraint(fields=['revaluation', 'asset_type', 'asset_id'], name='uniq_revaluation_asset'),
        ]

    def __str__(self):
        return f'{self.asset_label}: {self.previous_value} → {self.new_value}'

    @property
    def change_pct(self):
        if self.new_value is None or not self.previous_value:
            return None
        return ((self.new_value - self.previous_value) * 100 / self.previous_value).quantize(Decimal('0.1'))


class CollateralRevaluationPhoto(models.Model):
    """Photo taken at a revaluation (same GPS and photo checks as the first field visit)."""

    PHOTO_TYPE_CHOICES = [
        ('front', 'Front / overall'),
        ('side', 'Side'),
        ('rear', 'Rear'),
        ('interior', 'Interior'),
        ('plate', 'Plate / identification'),
        ('damage', 'Damage or wear'),
        ('other', 'Other'),
    ]

    line = models.ForeignKey(CollateralRevaluationLine, on_delete=models.CASCADE, related_name='photos')
    image = models.ImageField(upload_to='collateral/revaluation/%Y/%m/')
    caption = models.CharField(max_length=255, blank=True)
    photo_type = models.CharField(max_length=20, choices=PHOTO_TYPE_CHOICES, default='other', blank=True)
    captured_at = models.DateTimeField(null=True, blank=True)
    uploaded_at = models.DateTimeField(auto_now_add=True, null=True, blank=True)
    gps_lat = models.DecimalField(max_digits=12, decimal_places=8, null=True, blank=True)
    gps_lon = models.DecimalField(max_digits=12, decimal_places=8, null=True, blank=True)
    gps_accuracy_m = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    gps_weak_acknowledged = models.BooleanField(default=False)
    gps_attestation_note = models.TextField(blank=True)
    exif_gps_lat = models.DecimalField(max_digits=12, decimal_places=8, null=True, blank=True)
    exif_gps_lon = models.DecimalField(max_digits=12, decimal_places=8, null=True, blank=True)
    browser_vs_exif_distance_m = models.DecimalField(max_digits=12, decimal_places=1, null=True, blank=True)
    image_sha256 = models.CharField(max_length=64, blank=True, default='', db_index=True)
    image_dhash = models.CharField(max_length=16, blank=True, default='', db_index=True)
    taken_at = models.DateTimeField(null=True, blank=True)
    taken_at_source = models.CharField(max_length=10, blank=True, default='')
    reuse_matches = models.JSONField(default=list, blank=True)
    earlier_visit_matches = models.JSONField(
        default=list, blank=True,
        help_text='Photos from the first visit of this loan that look the same (an old photo sent again).',
    )
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+',
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['created_at', 'id']

    def __str__(self):
        return f'Revaluation photo {self.pk} ({self.line.asset_label})'


class CollateralAftercareAlert(models.Model):
    """One row per alert sent, so the hourly check does not repeat itself."""

    loan_request = models.ForeignKey(
        'loans.LoanRequest', on_delete=models.CASCADE, related_name='collateral_aftercare_alerts',
    )
    key = models.CharField(max_length=120, unique=True)
    message = models.CharField(max_length=300, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return self.key

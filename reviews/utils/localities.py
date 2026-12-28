"""Una sola forma de escribir cada localidad."""
from collections import Counter

SAN_NICOLAS = "San Nicolás"
SAN_NICOLAS_CITY = "San Nicolás de los Arroyos"


def _key(value):
    # Import diferido: gota_stats importa los modelos de reviews.
    from gota_stats.locations import normalized_label

    return normalized_label(value or "")


def _san_nicolas(province, latitude, longitude):
    """Barrio porteño o ciudad: manda la ubicación y, si falta, la provincia."""
    try:
        lat, lon = float(latitude), float(longitude)
    except (TypeError, ValueError):
        lat = lon = None

    if lat is not None:
        if -34.71 <= lat <= -34.52 and -58.54 <= lon <= -58.33:
            return SAN_NICOLAS
        if -33.6 <= lat <= -33.1 and -60.5 <= lon <= -59.9:
            return SAN_NICOLAS_CITY

    return SAN_NICOLAS_CITY if province == "Buenos Aires" else SAN_NICOLAS


def canonical_locality(location, province="", latitude=None, longitude=None):
    """
    Corrige tildes, mayúsculas y espacios. No cambia una localidad por otra
    (salvo San Nicolás) y acepta las que no están en el catálogo.
    """
    from gota_stats.locations import locality_catalog
    from reviews.models import Cafe

    location = " ".join((location or "").split())
    key = _key(location)

    if not key:
        return location

    if key in ("san nicolas", "san nicolas de los arroyos"):
        if key == "san nicolas":
            return _san_nicolas(province, latitude, longitude)
        return SAN_NICOLAS_CITY

    # El catálogo tiene alias (CABA); solo sirve si es el mismo nombre.
    spellings = {
        catalog_province: name
        for (catalog_province, catalog_key), name in locality_catalog().items()
        if catalog_key == key and _key(name) == key
    }

    if province in spellings:
        return spellings[province]
    if len(set(spellings.values())) == 1:
        return next(iter(spellings.values()))

    # Fuera del catálogo: la forma que ya usa la mayoría de las cafeterías.
    used = Counter(
        name
        for name in Cafe.objects.order_by("id").values_list("location", flat=True)
        if _key(name) == key
    )
    return used.most_common(1)[0][0] if used else location


def matching_locations(zone, partial=False):
    """Localidades guardadas que equivalen a la zona (o la contienen)."""
    from reviews.models import Cafe

    key = _key(zone)

    if not key:
        return []

    names = Cafe.objects.order_by("location").values_list("location", flat=True)
    return [
        name for name in names.distinct()
        if _key(name) == key or (partial and key in _key(name))
    ]

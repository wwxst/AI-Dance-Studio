from app.config import settings


def test_price_calculation_defaults():
    assert round(settings.price_for_resolution("480p") * 10, 2) == 1.00
    assert round(settings.price_for_resolution("720p") * 10, 2) == 1.50
    assert round(settings.price_for_resolution("1080p") * 10, 2) == 2.00

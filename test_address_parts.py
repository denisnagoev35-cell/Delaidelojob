import unittest
from posting import _clean_location_lines as clean, _clean_place as place


class AddressParts(unittest.TestCase):
    def test_shift(self):
        text = "📍 Москва, м. Новаторское, null\n⭐ Разовая смена · 28.12\n⏰ 12:00–12:00"
        self.assertEqual(clean(text), text.replace(", null", ""))

    def test_multiple(self):
        self.assertEqual(place("null, Москва, None, ул. Мира, 2; null; Химки, NULL"), "Москва, ул. Мира, 2; Химки")
        self.assertEqual(clean("📍 null\n📍 Химки, null"), "📍 Химки")

    def test_real_name(self):
        text = "📍 Бар Null Point, Москва\nОтклик: @null"
        self.assertEqual(clean(text), text)

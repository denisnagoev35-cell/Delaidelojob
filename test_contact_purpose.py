import unittest

import bot
import posting as p


class ContactPurpose(unittest.TestCase):
    def test_preview(self):
        p.init(bot)
        for note in (None, "пиши Нелли", "Нелли", "за подробностями пиши Нелли"):
            with self.subTest(note=note):
                d = dict(src="Бариста в Москве\n💬 За подробностями пиши Нелли: @example_hiring", tags=[])
                g = dict(venue="Кафе", place="Москва", positions=[dict(title="Бариста", pay="500 ₽ за час",
                         schedule="5/2", details=[], requirements=[])], contact_note=note, perks=[], highlight=[])
                text = p.assemble(d, g)["text"]
                self.assertIn("@example_hiring (за подробностями пиши Нелли)", text)
                self.assertEqual(text.count("@example_hiring"), 1)

    def test_preserve_other_instructions(self):
        src = "За подробностями пишите Анне: @example_hiring"
        contacts = ["@example_hiring"]
        note = "пишите Анне"
        for source, ids in ((src, ["@other_user"]), (src, contacts + ["@other_user"]),
                            ("Пишите Анне: @example_hiring", contacts)):
            self.assertEqual(p._contact_purpose(note, source, ids), note)
        self.assertEqual(p._contact_purpose("пришлите резюме", src, contacts), "пришлите резюме")
        self.assertEqual(p._contact_purpose("пишите Анне, не звонить", src, contacts),
                         "за подробностями пишите Анне, не звонить")

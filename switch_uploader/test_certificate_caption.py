import unittest
from telethon.tl.types import MessageEntityBlockquote, MessageEntityTextUrl
from five_upload import certificate_caption


class CertificateCaptionTests(unittest.TestCase):
    def test_quote_and_two_links(self):
        note = "وصف 🎮"
        caption, entities = certificate_caption(note)
        footer = 'Buy a Certificate "Tab Here"\nشراء شهادة سنوية "اضغط هنا"'
        self.assertEqual(caption, note + "\n\n" + footer)
        def span(entity):
            return caption.encode("utf-16-le")[entity.offset*2:(entity.offset+entity.length)*2].decode("utf-16-le")
        self.assertIsInstance(entities[0], MessageEntityBlockquote)
        self.assertEqual(span(entities[0]), footer)
        for entity, label in zip(entities[1:], ("Tab Here", "اضغط هنا")):
            self.assertIsInstance(entity, MessageEntityTextUrl)
            self.assertEqual(span(entity), label)
            self.assertEqual(entity.url, "https://t.me/iKira18")

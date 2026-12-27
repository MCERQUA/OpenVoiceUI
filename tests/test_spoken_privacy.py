"""Invented speech controls. No network, credentials or customer fixtures."""
import unittest
from unittest.mock import patch

from services import spoken_privacy as privacy


class SpokenPrivacyTests(unittest.TestCase):
    def test_spoken(self):
        samples = [
            ("key is ", "123456"),
            ("password: ", "one two three four"),
            ("token ", "8 7 6 5 4"),
            ("secret ", "65-43-21"),
            ("the api key is ", "A 1 B 2 C 3 D 4 E 5 F 6 G 7 H 8"),
            ("value ", "z7ab c8de f9gh j2kl"),
            ("value ", "A7BX-9PQZ-FG4H-UY8E"),
            ("value ", "jK7dLs9nRa4hT3qX"),
            ("value ", "a-one-b-two-c-three-d-four-e-five-f-six-g-seven-h-eight"),
            ("value ", "abcd-1234-efgh-5678"),
            ("token: ", "m123x456"),
            ("password ", "8 dash 1 dash 3 dash 0"),
        ]
        for prefix, fake in samples:
            with self.subTest(index=samples.index((prefix, fake))):
                result = privacy.mask_spoken(prefix + fake + ".")
                self.assertEqual(result, prefix + privacy.MARK + ".")
                self.assertEqual(privacy.mask_spoken(result), result)
                self.assertIn("private credential field", privacy.safe_turn(prefix + fake))

    def test_ordinary(self):
        samples = (
            "Call me at 416-555-0101.", "My number is +1 (604) 555 0142.",
            "Phone 212 555 0123 ext 19.", "The year is 2026.",
            "The policy number is 12345678901234567890.",
            "Policy number AB12345678901234.", "Policy ABCD-1234-EFGH-5678.",
            "Claim number QP1234567890123456.", "12 Elm Street, Apt 4B.",
            "Unit 21 at 417 Queen St W.", "123 Main Street, Toronto ON M5V 2T6.",
            "The address is 44B King Road.", "That costs $5,430.50.",
            "The price is 12345 dollars.", "A total of 12.75 plus tax.",
            "2026-12-27 at 18:15.", "12/24/2026 works.", "April 5 at 3 pm.",
            "Please reset my password.", "The key is under the mat.",
            "I forgot the secret question.", "Is the token valid?",
            "Can you give me a key?", "One two three, can you hear me?",
            "We have 24 boxes of 12.", "The thermostat reads 70.",
            "Our appointment is at 9:15.", "The master key opens the door.",
            "Call about invoice 2026-012345.", "A password is required.",
            "I saw a five star review.", "Meet at 12 West 7th Street.",
        )
        for text in samples:
            with self.subTest(text=text):
                self.assertEqual(privacy.safe_turn(text), text)

    def test_build_artifacts(self):
        for kind in ("plan", "review", "build"):
            path = "canvas-pages/_data/forge-" + kind + "-" + "a57e" * 8 + ".json"
            self.assertEqual(privacy.mask_spoken(path), path)

    def test_machine_ids_scoped_to_matching_paths(self):
        ref = "a57e" * 8
        packet = '{"id":"' + ref + '"}'
        img = ("workspace/uploads/workshop-preview-" + "a23b" * 2 +
               "-1da2-42be-a234-" + "af14" * 3 + "__abc987de.jpg")
        request = "Read " + img + " then write forge-build-" + ref + ".json " + packet
        self.assertEqual(privacy.safe_turn(request), request)
        self.assertNotIn(ref, privacy.mask_spoken(packet))
        self.assertNotIn(ref, privacy.mask_spoken("token " + ref))

    def test_fail_closed(self):
        with patch.object(privacy, "_mixed", side_effect=RuntimeError()):
            self.assertEqual(privacy.mask_spoken("test"), privacy.MARK)

    def test_nested(self):
        self.assertEqual(privacy.mask_tree({"turns": ["token 98765", 7]}),
                         {"turns": ["token " + privacy.MARK, 7]})


if __name__ == "__main__":
    unittest.main()

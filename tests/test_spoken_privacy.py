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



class LinkBoundaryTests(unittest.TestCase):
    def test_links_and_filenames(self):
        suffix = "a12fea09" * 4
        for base in ("https://example.invalid/assets/", "http://example.invalid/",
                     "/uploads/", "/pages/", "/generated_music/", "workspace/uploads/",
                     "/home/node/workspace/uploads/", "folder/sub/", ""):
            path = base + "picture-" + suffix + ".png?exp=1234567890&sig=" + suffix
            line = "Open [" + path + "](" + path + ") then call me."
            self.assertEqual(privacy.safe_turn(line), line)
            self.assertEqual(privacy.mask_spoken(path + " key 1234"), path + " key " + privacy.MARK)
        for ext in ("png", "flac", "pptx"):
            sentence = "See /uploads/" + suffix + "." + ext + "."
            self.assertEqual(privacy.mask_spoken(sentence), sentence)
        self.assertEqual(privacy.mask_spoken("https://example.invalid/" + suffix),
                         "https://example.invalid/" + suffix)

    def test_embedded_secrets(self):
        tail = "&exp=1234567890&sig=" + "ade12345" * 4
        for name in ("api_key", "key", "token", "secret", "password", "TOKEN", "api%5Fkey"):
            url = "https://example.invalid/path?" + name + "="
            self.assertEqual(privacy.mask_spoken(url + "fake%20text" + tail),
                             url + privacy.MARK + tail)
        self.assertEqual(privacy.mask_spoken("https://tester:fake@example.invalid/"),
                         "https://" + privacy.MARK + "@example.invalid/")
        example = "gh" + "p_" + "b" * 25
        self.assertNotIn(example, privacy.mask_spoken("/uploads/" + example + ".png"))
        self.assertEqual(privacy.mask_spoken("/pages/demo.html?key=123&sig=plain"),
                         "/pages/demo.html?key=" + privacy.MARK + "&sig=plain")

    def test_password_context(self):
        word = "Demo!472"
        self.assertEqual(privacy.mask_spoken("Test123.abc", "login"), privacy.MARK)
        self.assertEqual(privacy.mask_spoken(word), word)
        self.assertEqual(privacy.mask_spoken(word, "Check your login"), privacy.MARK)
        self.assertIn("private credential field", privacy.safe_turn(word, "Your password?"))
        for normal in ("Meet at 4!", "416-555-0191", "12-May-2026", "hello@example.invalid",
                       "my4th@example.invalid", "Unit 4B", "8.50 CAD", "/pages/part-9.html"):
            self.assertEqual(privacy.mask_spoken(normal, "Check your password"), normal)


class EstimateTests(unittest.TestCase):
    def test_estimate_text_survives_intact(self):
        lines = [
            "OPEN CELL FOAM 6\n1450\nEXTERIOR WALL",
            "CUSTOMER ESTIMATE 0015550102020\r\nTOTAL",
            "A FULL LEVEL AND CLOSED 3 AND 5 IN",
            "6 INCHES OF OPEN CELL",
            "WALL 1200 ROOF 1600",
            "OPEN-CELL-FOAM-2-INCHES",
            "CALL 416-555-0136 FOR 1250 SQUARE FEET AT 3 INCHES",
            "TOTAL PRICE $4,350.00 PLUS TAX",
            "MATERIAL 2X4 1200 SQUARE FEET",
            "KEY\n123456\nCUSTOMER",
            "A1B2C3D4\r\nE5F6G7H8",
            "A1B2C3D4\u2028E5F6G7H8",
        ]
        for text in lines + ["\n".join(lines)]:
            with self.subTest(text=text):
                self.assertEqual(privacy.safe_turn(text), text)

    def test_music_and_design_lists(self):
        ref = "a57e" * 8
        for text in ("minor key 123", "MAJOR  KEY 987", "D minor key 1234",
                     "ID " + ref, "Screen ID: " + ref, "ID " + "17" * 16):
            self.assertEqual(privacy.safe_turn(text), text)
        self.assertEqual(privacy.mask_spoken("minor key 123, token 234"),
                         "minor key 123, token " + privacy.MARK)
        self.assertEqual(privacy.mask_spoken("ID " + ref + "\n" + ref),
                         "ID " + ref + "\n" + privacy.MARK)

    def test_credentials_still_masked(self):
        ref = "a57e" * 8
        for code in (ref, " ".join(ref), "a57e8b12 491b210a",
                     "A ONE B TWO C THREE D FOUR E FIVE F SIX G SEVEN H EIGHT",
                     "ABCD-5678-EFGH-1234"):
            for prefix in ("", "here is the key "):
                self.assertEqual(privacy.mask_spoken(prefix + code), prefix + privacy.MARK)
        self.assertEqual(privacy.mask_spoken("key 123\n456"), "key " + privacy.MARK + "\n456")


if __name__ == "__main__":
    unittest.main()

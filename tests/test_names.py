import unittest

from etl.names import best, more_words

G = "גרם"


class Names(unittest.TestCase):
    def test_a_supplier_carton_is_not_what_is_sold(self):
        name, qty, unit, pack = best([("אסם קרקר זהב 12*150גרם", "150", G), ("קרקר זהב אסם 150 גרם", "150.00", G), ("קרקר זהב", "150", G)])
        self.assertEqual((name, qty, unit, pack), ("קרקר זהב אסם 150 גרם", "150", G, 1))
        # Also when no other chain sells it.
        self.assertEqual(best([("קרם קרקר אסם 16*250 גרם", "250", G)]), ("קרם קרקר אסם 250 גרם", "250", G, 1))
        # Not even when the chain multiplied it.
        self.assertEqual(best([("קרקר כפרי 12*140 גר'", "1680", G), ("קרקר כפרי 140 גר", "140", G), ("פיטנס קרקר כפרי", "140", G)])[1:], ("140", G, 1))

    def test_the_count_in_a_carton_gives_way_to_a_plain_name(self):
        name, qty, _, pack = best([("צ'יטוס קראנצ' בוטנים 70 גר' 38 יח'", "1", "יחידה"), ("צ'יטוס קראנצ' חמאת בוטנים 70 גרם", "70", G),
                                   ("ציטוס קראנצ חמאת בוט", "70.00", G), ("צ'יטוס קראנצ' בוטנים", "70", G)])
        self.assertEqual((name, qty, pack), ("צ'יטוס קראנצ' חמאת בוטנים 70 גרם", "70", 1))

    def test_a_pack_of_several_says_how_many(self):
        bamba = [("במבה חטיף בוטנים אסם", "250.00", G), ("במבה 10*25 גרם", "250.00", G), ("מארז במבה 25 גרם * 10 יח", "1", "יחידות"), ("במבה אוסם מארז 25X10ג'", "250", G)]
        name, qty, unit, pack = best(bamba)
        self.assertEqual((qty, unit, pack), ("250", G, 10))
        self.assertIn("10", name)
        self.assertEqual(best([("נביעות שישייה 6 * 1.5 ליטר", "1.5", "ליטר"), ("מים שישייה 1.5 ל' נביעות", "1.5", "ליטר"), ("מים מינרליים נביעות", "9", "ליטר")])[1:],
                         ("9000", "מיליליטר", 6))

    def test_a_word_that_sounds_like_a_pack(self):
        self.assertEqual(best([("בייגלה שמיניות עם מלח 400 גרם", "400", G), ("בייגלה שמיניות 400 גר", "400", G)])[1:], ("400", G, 1))
        self.assertEqual(best([("פיתות כוסמין שמינייה 400 גר", "400", G), ("פיתות כוסמין 8 * 50 גרם", "400", G)])[1:], ("400", G, 8))
        self.assertEqual(best([("קינדר בואנו וופל לבן שלישייה 39x3 גר", "117", G)])[1:], ("117", G, 3))

    def test_a_box_of_tea_bags_is_not_a_pack(self):
        self.assertEqual(best([("תה ירוק יסמין 25 שקי 2*25 גרם", "50", G), ("תה ירוק יסמין", "50", G)])[1:], ("50", G, 1))

    def test_a_name_cut_in_the_middle(self):
        self.assertEqual(best([("עוגת הבית שיש אסם 40", "400.00", G), ("עוגת הבית שיש אסם 400 גר", "400", G)])[0], "עוגת הבית שיש אסם 400 גר")

    def test_a_kilo_that_means_unknown(self):
        self.assertEqual(best([("מגבות נייר 6 יחידות", "6", "יחידות"), ("מגבות נייר", "1", "קילוגרם")])[1:], ("6", "יחידות", 1))

    def test_nothing_is_known(self):
        self.assertEqual(best([("מוצר", "", "")]), ("מוצר", "", "", 1))

    def test_words_of_other_chains_help_a_search(self):
        self.assertEqual(more_words("קרקר זהב", [("קרקר זהב", "", ""), ("אסם קרקר זהב", "", ""), ("קרקר זהב אסם 150 גרם", "", "")]), "אסמ")


if __name__ == "__main__":
    unittest.main()

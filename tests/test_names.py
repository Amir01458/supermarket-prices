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

    def test_notes_of_the_supplier_are_left_out(self):
        self.assertEqual(best([("תלמה-כיפלי צ'יפס 50 גר' (35)", "50", G)])[0], "תלמה-כיפלי צ'יפס 50 גר'")
        self.assertEqual(best([("11212358 פנטן אקטיב שמפו לחות 600מל", "600", "מיליליטר")])[0], "פנטן אקטיב שמפו לחות 600מל")
        self.assertEqual(best([("שוקולד מילקה אוראו 1/16 92 גר'", "92", G)])[0], "שוקולד מילקה אוראו 92 גר'")
        bamba = ["במבה 80 גרם", "במבה 80 גר", "חטיף במבה קלאסית כלפ", "חטיף במבה קלאסית כלפ", "במבה קלאסי כלפ.40*80גרם", "במבה קלאסי 80 גרם", "במבה קלאסי 80 ג", "אסם במבה 80 גרם"]
        self.assertEqual(best([(name, "80", G) for name in bamba])[0], "במבה קלאסי 80 גרם")

    def test_one_chain_does_not_confirm_itself(self):
        said = [("קינדר טריס חמישייה 102.5 גר", "103", G), ("קינדר טריס", "102.5", G), ("קינדר טריס 5 * 102 גרם", "510", G)]
        self.assertEqual(best(said)[1:], ("102.5", "גרם", 1))

    def test_five_together_are_not_five_times_as_much(self):
        right = [("קינדר טריס חמישייה 102.5 גר", "102.5", G)] * 9
        self.assertEqual(best(right + [("קינדר טריס 5 * 102 גרם", "510", G), ("קינדר טריס חמישיה 5*102 גרם", "510", G)])[1:], ("102.5", "גרם", 1))
        # Also when they round it in different ways, or write what is inside.
        said = [("הפי היפו חמישיה", str(n), G) for n in (102, 103, 104, 103.5)] + [("הפי היפו 5*20 גרם", "100", G)]
        self.assertEqual(best(said + [("הפי היפו חמישיה 5 * 103.4 גרם", "517", G)] * 3)[2:], ("גרם", 1))
        # Of a six-pack some do give the whole.
        each = [("שישיית עגבניות 400 גרם", "400", G)] * 6
        self.assertEqual(best(each + [("עגבניות 6*400 גרם", "2400", G)] * 3)[1:], ("2400", "גרם", 6))

    def test_pretzels_in_the_shape_of_an_eight(self):
        said = [("בייגלה שמיניות קטנות 400 גרם", "400", G)] * 3 + [("בייגלה שמיניות אסם 12*400 גרם", "400", G)] * 2
        self.assertEqual(best(said)[1:], ("400", "גרם", 1))

    def test_a_pack_whose_size_comes_first(self):
        self.assertEqual(best([("רביעיית טונה בשמן זית 140X4 גרם", "560", G), ("טונה בשמן זית", "560", G)])[1:], ("560", "גרם", 4))
        self.assertEqual(best([("המבורגר גומי מיני 9 גרם * 20 יח' בשקית 180 גרם", "180", G)])[3], 20)

    def test_a_kilo_that_no_one_else_knows_of(self):
        self.assertEqual(best([("פטרוזיליה ארוז", "1", "קילוגרם"), ("פטרוזיליה ארוז", "1", "יחידות"), ("פטרוזיליה", "0.00", "Unknown")])[1:3], ("", ""))
        self.assertEqual(best([("סוכר לבן", "1", "קילוגרם"), ("סוכר לבן", "1", "קילוגרם")])[1:3], ("1000", "גרם"))
        self.assertEqual(best([("סוכר לבן 1 קג", "1", "קילוגרם"), ("סוכר", "", ""), ("סוכר", "", "")])[1:3], ("1000", "גרם"))

    def test_the_fat_is_part_of_the_name(self):
        said = [("חלב מועשר ויטמין D 1 ליטר", "1", "ליטר"), ("חלב מועשר ויטמין D 1 ליטר", "1", "ליטר"), ("חלב מועשר %3 ויטמין D 1 ליטר", "1", "ליטר"), ("חלב 3% מועשר", "1", "ליטר")]
        self.assertEqual(best(said)[0], "חלב מועשר 3% ויטמין D 1 ליטר")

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

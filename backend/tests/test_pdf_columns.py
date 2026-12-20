from app.processing.office import _pdf_page_items


class Page:
    width = 200

    def find_tables(self):
        return []

    def extract_text_lines(self, **kwargs):
        def line(top, left, right):
            chars = []
            for text, x in ((left, 10), (right, 115)):
                for i, char in enumerate(text):
                    chars.append(
                        {
                            "text": char,
                            "x0": x + i * 5,
                            "x1": x + i * 5 + 4,
                            "top": top,
                            "bottom": top + 8,
                            "size": 8,
                            "doctop": top,
                            "upright": True,
                        }
                    )
            return {
                "top": top,
                "bottom": top + 8,
                "x0": 10,
                "text": left + " " + right,
                "chars": chars,
            }

        return [line(i * 10, f"left{i}", f"right{i}") for i in range(5)]


def test_two_columns_are_read_separately():
    items = list(_pdf_page_items(Page(), 1))
    assert len(items) == 2
    assert "right" not in items[0][1]
    assert "left" not in items[1][1]
    assert "left4" in items[0][1]
    assert "right4" in items[1][1]


def test_small_page_width_does_not_fail():
    page = Page()
    page.width = 1
    assert list(_pdf_page_items(page, 1))


def test_single_column_lines_are_not_split():
    page = Page()
    original = page.extract_text_lines

    def single_column(**kwargs):
        lines = original(**kwargs)
        for line in lines:
            for char in line["chars"]:
                if char["x0"] >= 115:
                    char["x0"] -= 76
                    char["x1"] -= 76
        return lines

    page.extract_text_lines = single_column
    items = list(_pdf_page_items(page, 1))
    assert len(items) == 1
    assert "left0 right0" in items[0][1]


def test_column_split_preserves_spaces_missing_from_glyphs():
    page = Page()
    lines = page.extract_text_lines()
    for line in lines:
        line["text"] = line["text"].replace("left", "le ft").replace("right", "ri ght")
    page.extract_text_lines = lambda **kwargs: lines
    left, right = list(_pdf_page_items(page, 1))
    assert left[1].splitlines() == [f"le ft{i}" for i in range(5)]
    assert right[1].splitlines() == [f"ri ght{i}" for i in range(5)]

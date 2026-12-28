"""The unguided project of Part 8: which tests cover a file? (lesson 8.10)"""

import gzip
from typing import cast

import pytest
from sqlalchemy.orm import Session, sessionmaker

from atlas.agent.codebase import Codebase, FoundCode, ProjectFiles
from atlas.agent.toolbox import ToolBox
from atlas.agent.tools import code_tools
from atlas.llm import Message, ToolCall
from atlas.sandbox import as_tar
from tests.fake_llm import FakeEmbeddings

FILES = {
    "shop/cart.py": "class Cart: ...",
    "shop/lonely.py": "x = 1",
    "tests/shop/test_cart.py": "from shop.cart import Cart",
    "tests/shop/test_page.py": "import shop.cart\nshop.cart.Cart()",
    "tests/shop/test_order.py": "from shop.cart import Cart",
    "tests/shop/test_trolley.py": "cartoon = 'not a cart_test'",
    "tests/shop/helpers.py": "import shop.cart",
    "docs/test_cart.py": "import shop.cart",
}


def codebase_of(files: dict[str, str]) -> Codebase:
    return Codebase(
        cast("sessionmaker[Session]", None),
        FakeEmbeddings(),
        "a/shop",
        ProjectFiles(gzip.compress(as_tar(files))),
    )


def find_tests(files: dict[str, str], path: str) -> Message:
    return ToolBox(code_tools(codebase_of(files))).run(ToolCall("1", "find_tests", {"path": path}))


def test_the_test_in_the_matching_folder_comes_first_then_the_most_mentions() -> None:
    answer = find_tests(FILES, "shop/cart.py")

    assert not answer.is_error
    assert answer.content.splitlines() == [
        "tests/shop/test_cart.py, mentions cart 2 times",
        "tests/shop/test_page.py, mentions cart 3 times",
        "tests/shop/test_order.py, mentions cart 2 times",
    ]


def test_among_files_with_the_same_name_the_matching_folder_wins() -> None:
    files = {
        "shop/utils.py": "",
        "tests/admin/test_utils.py": "utils utils utils",
        "tests/shop/test_utils.py": "utils",
        "tests/shop/test_cart.py": "utils utils utils utils",
    }

    answer = find_tests(files, "shop/utils.py")

    assert [line.split(",")[0] for line in answer.content.splitlines()] == [
        "tests/shop/test_utils.py",
        "tests/admin/test_utils.py",
        "tests/shop/test_cart.py",
    ]


def test_a_file_without_tests_is_an_answer_not_a_mistake() -> None:
    answer = find_tests(FILES, "shop/lonely.py")

    assert not answer.is_error
    assert answer.content == "No test file mentions lonely."


@pytest.mark.parametrize("path", ["shop/basket.py", "/etc/passwd", "../shop/cart.py"])
def test_an_invented_path_is_a_mistake_the_model_can_correct(path: str) -> None:
    answer = find_tests(FILES, path)

    assert answer.is_error and "search_codebase" in answer.content


def test_at_most_five_are_shown() -> None:
    many = {f"tests/test_{number}.py": "import shop.cart" for number in range(9)}

    answer = find_tests({"shop/cart.py": "", **many}, "shop/cart.py")

    assert len(answer.content.splitlines()) == 5


def test_a_found_place_brings_its_surroundings_and_an_example_of_its_use() -> None:
    """All that the next phase knows of the search (lesson 10.6)."""
    cart = "\n".join(f"line {number}" for number in range(1, 101))
    codebase = codebase_of({**FILES, "shop/cart.py": cart})

    shown = codebase.found(FoundCode(path="shop/cart.py", start_line=50, end_line=52))

    assert "lines 30-72 of 100" in shown
    assert "How its tests use it:\n\ntests/shop/test_cart.py" in shown
    assert "from shop.cart import Cart" in shown


def test_a_found_place_without_tests_is_still_found() -> None:
    shown = codebase_of(FILES).found(FoundCode(path="shop/lonely.py", start_line=1, end_line=1))

    assert "x = 1" in shown and "tests" not in shown

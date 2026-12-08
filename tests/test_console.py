import io
import sys
import unittest
from unittest.mock import patch

from src.console import make_output_unicode_safe


class OutputEncodingTest(unittest.TestCase):
    def test_unencodable_task_names_do_not_stop_logging(self):
        buffer = io.BytesIO()
        stream = io.TextIOWrapper(buffer, encoding="cp1250", newline="\n")
        with (
            patch.object(sys, "stdout", stream),
            patch.object(sys, "stderr", stream),
        ):
            make_output_unicode_safe()
            print("Creating top-level task: Launch \u2192 \U0001f680")
            stream.flush()

        self.assertEqual(
            buffer.getvalue().decode("cp1250"),
            "Creating top-level task: Launch \\u2192 \\U0001f680\n",
        )


if __name__ == "__main__":
    unittest.main()

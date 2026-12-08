import sys


def make_output_unicode_safe():
    """Keep logging task names the console encoding cannot show.

    On Windows a redirected log uses the ANSI code page, so printing a source
    task name with an emoji or arrow would otherwise stop the script midway.
    """
    for stream in (sys.stdout, sys.stderr):
        if callable(getattr(stream, "reconfigure", None)):
            stream.reconfigure(errors="backslashreplace")

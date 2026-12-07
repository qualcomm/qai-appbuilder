from qai.platform.tool_docs import SHELL_NOTES_SECTION


def test_shell_notes_steer_inline_code_to_files() -> None:
    assert "node -e" in SHELL_NOTES_SECTION
    assert "python -c" in SHELL_NOTES_SECTION
    assert "run_code" in SHELL_NOTES_SECTION
    assert "write tool" in SHELL_NOTES_SECTION

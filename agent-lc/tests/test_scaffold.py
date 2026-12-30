from agent_lc.service.scaffold import NeutralToolLoop


def test_system_prompt_is_the_file_text_without_its_comment_header():
    loop = NeutralToolLoop("neutral-tool-loop@0.1.1")
    assert loop.system_prompt.strip()
    assert not loop.system_prompt.lstrip().startswith("<!--")
    assert loop.system_prompt.endswith("\n")


def test_a_given_prompt_is_used_as_is():
    assert NeutralToolLoop("neutral-tool-loop@0.1.1", "Be brief.\n").system_prompt == "Be brief.\n"

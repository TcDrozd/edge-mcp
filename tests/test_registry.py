from pathlib import Path

import pytest

from edge_mcp.registry import RegistryError, load_tools


def write(tmp_path, text):
    p = tmp_path / "tools.yaml"
    p.write_text(text)
    return p


def test_example_enables_only_ping():
    example = Path(__file__).resolve().parents[1] / "tools.example.yaml"
    assert [spec.name for spec in load_tools(example) if spec.enabled] == ["ping"]


def test_example_file_loads(all_tools_file):
    names = {s.name for s in load_tools(all_tools_file)}
    assert names == {"ping", "homelab_status", "ha_states", "ha_history", "frigate_events", "agent_chat_history"}


def test_unknown_tool_fails(tmp_path):
    with pytest.raises(RegistryError, match="Unknown tool"):
        load_tools(write(tmp_path, "tools:\n  shell:\n    enabled: true\n"))


def test_write_scope_refused_in_v1(tmp_path):
    with pytest.raises(RegistryError, match="not allowed"):
        load_tools(write(tmp_path, "tools:\n  ping:\n    enabled: true\n    scope: homelab.write\n"))


def test_group_must_use_allowlisted_entities(tmp_path):
    text = """
tools:
  ha_states:
    target: http://ha:8123
    credential_env: HA_TOKEN
    entities: [light.a]
    groups:
      living_room: [light.a, lock.front_door]
"""
    with pytest.raises(RegistryError, match="not in 'entities'"):
        load_tools(write(tmp_path, text))


def test_target_must_be_http(tmp_path):
    text = "tools:\n  frigate_events:\n    target: file:///etc/passwd\n    cameras: [a]\n    labels: [b]\n"
    with pytest.raises(RegistryError, match="http"):
        load_tools(write(tmp_path, text))


def test_disabled_tools_are_still_validated(tmp_path):
    with pytest.raises(RegistryError, match="credential_env"):
        load_tools(write(tmp_path, "tools:\n  ha_states:\n    enabled: false\n    target: http://ha\n    entities: [a.b]\n"))

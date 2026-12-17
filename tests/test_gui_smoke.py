from __future__ import annotations

import pytest

from app.interface.gui.main import compare_page, design_page, home_page, pics_page


@pytest.mark.asyncio
async def test_gui_pages_build(user):
    await user.open("/")
    await user.should_see("PICS Kinetics Platform")
    await user.open("/design")
    await user.should_see("Experiment design and simulation")
    await user.open("/pics")
    await user.should_see("PICS lookup and experiment quantification")
    await user.open("/compare")
    await user.should_see("Compare experiment and simulation")


@pytest.mark.asyncio
async def test_gui_pics_search_lists_real_curves(user):
    await user.open("/pics")
    user.find("Search curves").click()
    await user.should_see("PICS_", retries=50)


@pytest.mark.asyncio
async def test_gui_design_loads_yaml_into_form(user):
    await user.open("/design")
    user.find("Load YAML").click()
    await user.should_see("YAML loaded", retries=30)

@pytest.mark.asyncio
async def test_gui_compare_lists_acceptance_runs_from_disk(user):
    await user.open("/compare")
    await user.should_see("final_", retries=30)

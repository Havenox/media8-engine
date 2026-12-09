from copy import deepcopy
from pathlib import Path

import pytest

from media8_engine import edit_presets as library

FIXTURES = Path(__file__).parent / "fixtures" / "008"


def test_one_edit_preset_only(tmp_path):
    (original,) = library.catalog(tmp_path)
    assert original["type"] == "edit-preset"
    assert library.resolve(tmp_path, "demo")["edit_preset"] == "media8-preset-v1@1.0.0"
    other = deepcopy(original)
    other["id"] = "minimal"
    other["engine_params"] = {
        k: v
        for k, v in original["engine_params"].items()
        if k in ("identity", "canvas", "qa", "camera")
    }
    library.publish(tmp_path, other)
    assert (
        "caption"
        not in library.resolve(tmp_path, "demo", edit_preset="minimal")["effective"]
    )
    library.set_default(tmp_path, "minimal", "Troca de padrão")
    assert library.initialize(tmp_path)["audit"][-1]["previous"] == "media8-preset-v1"
    assert library.resolve(tmp_path, "demo")["effective"] == other["engine_params"]
    assert (
        library.resolve(tmp_path, "demo", edit_preset=original["id"])["effective"]
        == original["engine_params"]
    )
    with pytest.raises(ValueError, match="inexistente"):
        library.resolve(tmp_path, "demo", edit_preset="missing")


def test_plan_76(tmp_path):
    for name in ("pulso-3d", "cliente-z"):
        library.publish(tmp_path, library.read(FIXTURES / (name + ".json")))
    gold = library.read(FIXTURES / "resolved-config.json")
    result = library.resolve(
        tmp_path,
        **{
            k: gold[k]
            for k in (
                "project_id",
                "edit_preset",
                "brand_kit",
                "revision",
                "overrides",
                "override_reason",
                "render_profile",
            )
        },
    )
    assert result == gold
    assert len(result["field_provenance"]) == 54
    assert sum(map(len, result["discarded"].values())) == 18
    for patch in ({"caption": {"enabled": False}}, {"identity": {"font": "Arial"}}):
        with pytest.raises(ValueError, match="override_reason"):
            library.resolve(
                tmp_path,
                "demo",
                edit_preset="pulso-3d",
                brand_kit="cliente-z",
                overrides=patch,
            )
        library.resolve(
            tmp_path,
            "demo",
            edit_preset="pulso-3d",
            brand_kit="cliente-z",
            overrides=patch,
            override_reason="Exceção",
        )


@pytest.mark.parametrize(
    "block,key,value",
    [
        ("canvas", "fps", False),
        ("camera", "min_gap_s", -1),
        ("identity", "logo", "../foo"),
        ("identity", "watermark", "C:/hidden"),
        ("caption", "unexpected", 0),
        ("qa", "safe_box", [0, 0, 5000, 5000]),
    ],
)
def test_closed_contract(tmp_path, block, key, value):
    (doc,) = library.catalog(tmp_path)
    doc["engine_params"][block][key] = value
    with pytest.raises(ValueError, match=f"/engine_params/{block}/{key}"):
        library.publish(tmp_path, doc)


def test_admin_and_compiler_select_one_preset(tmp_path):
    from fastapi.testclient import TestClient

    from media8_engine.api import create_app
    from media8_engine.config import Settings

    cfg = Settings(
        m8_studio_data=tmp_path / "studio",
        jobs_dir=tmp_path / "jobs",
        state_dir=tmp_path / "state",
        admin_api_key="local",
    )
    with TestClient(create_app(cfg)) as client:
        base = "/v1/library/edit-presets"
        default = "/v1/admin/default-edit-preset"
        seed = client.get(base).json()["edit_presets"][0]
        assert seed["id"] == "media8-preset-v1" and seed["type"] == "edit-preset"
        assert client.post(base, json={**seed, "type": "default"}).status_code == 422
        patch = {
            "id": "curto",
            "engine_params": {
                "camera": {
                    "allow_return": True,
                    "min_duration_s": 0.1,
                    "duration_s": 0.2,
                }
            },
        }
        new = client.post(base + "/media8-preset-v1/derive", json=patch)
        assert new.status_code == 200, new.text
        assert client.get(base + "/media8-preset-v1").json() == seed
        spec = {"duration": 3, "zooms": [{"t": 1, "volta": True, "duration": 0.2}]}

        def compile_for(name, **opts):
            return client.post(
                "/v1/projects/" + name + "/scene-compile",
                json={"spec": {**spec, **opts}},
            )

        assert compile_for("demo").status_code == 422
        body = {"default_edit_preset_id": "curto", "reason": "Alteração explícita"}
        assert client.put(default, json=body).status_code == 403
        assert (
            client.put(default, json=body, headers={"X-Admin-Key": "local"}).status_code
            == 200
        )
        response = compile_for("demo")
        assert response.status_code == 200, response.text
        assert response.json()["edit_preset"] == "curto@1.0.0"
        assert '"yoyo":true' in (cfg.projects_dir / "demo/hf/index.html").read_text(
            encoding="utf-8"
        )
        assert compile_for("other", edit_preset=seed["id"]).status_code == 422
        library.set_default(cfg.library_dir, seed["id"], "Retorno")
        assert compile_for("demo").json()["edit_preset"] == "curto@1.0.0"


def test_origin_and_explicit_selection_match(tmp_path, monkeypatch):
    (preset,) = library.catalog(tmp_path)
    touched = []
    original = library.get

    def tracked(*args, **kwargs):
        touched.append(args[1])
        return original(*args, **kwargs)

    monkeypatch.setattr(library, "get", tracked)
    result = library.resolve(tmp_path, "a")
    assert touched == [preset["id"]]
    assert (
        result["effective"]
        == library.resolve(tmp_path, "a", edit_preset=preset["id"])["effective"]
    )
    assert result["brand_kit"] is None
    patch = {"timing": {"transitions": {"split_enter": 0}}}
    updated = library.resolve(tmp_path, "a", overrides=patch)
    assert updated["effective"]["timing"]["transitions"]["split_enter"] == 0
    assert updated["field_provenance"]["/timing/transitions/split_enter"].startswith(
        "overrides.json"
    )
    for required in ("canvas", "identity", "camera", "qa"):
        doc = deepcopy(preset)
        del doc["engine_params"][required]
        with pytest.raises(ValueError, match=f"/engine_params/{required}"):
            library.publish(tmp_path, doc)


def test_legacy_reopen_and_failed_revision(tmp_path, monkeypatch):
    from media8_engine import scene_builder, recipe
    from media8_engine.config import Settings

    cfg = Settings(m8_studio_data=tmp_path)
    root = cfg.library_dir
    (base,) = library.catalog(root)
    library.derive(
        root, base["id"], {"id": "wide", "engine_params": {"canvas": {"width": 2048}}}
    )
    library.set_default(root, "wide", "Troca")
    project = cfg.projects_dir / "old"
    spec = {
        "duration": 4,
        "brand_kit": "historic",
        "scenes": [{"id": "c1", "start": 0, "end": 3}],
    }
    library.write(project / "recipe/project.spec.json", spec)
    library.write(
        root / "brand-kits/historic.json",
        {"colors": {"accent": "#ABCDEF"}, "rules": {"zoom_scale": 1.2}},
    )
    scene_builder.compile_project_scenes(cfg, "old", spec)
    old = recipe.resolve_project(cfg, "old")
    assert old["effective"]["canvas"]["width"] == 1080
    assert old["effective"]["camera"]["scale_peak"] == 1.2
    assert old["effective"]["identity"]["accent"] == "#ABCDEF"
    html = (project / "hf/index.html").read_bytes()

    def fail(*args):
        raise OSError("simulação de gravação interrompida")

    monkeypatch.setattr(recipe, "save", fail)
    with pytest.raises(OSError):
        scene_builder.compile_project_scenes(cfg, "old", {**spec, "title": "new"})
    assert (project / "hf/index.html").read_bytes() == html
    assert recipe.resolve_project(cfg, "old") == old


def test_legacy_implicit_brand_is_scoped_to_existing_recipe(tmp_path):
    from media8_engine import scene_builder, recipe
    from media8_engine.config import Settings

    cfg = Settings(m8_studio_data=tmp_path)
    root = cfg.library_dir
    library.write(
        root / "brand-kits/consultorio-elegancia.json",
        {"colors": {"accent": "#0000FF"}},
    )
    old = cfg.projects_dir / "old"
    spec = {"duration": 3}
    library.write(old / "recipe/project.spec.json", spec)
    (old / "hf").mkdir()
    approved = b"<html>Composicao aprovada</html>"
    (old / "hf/index.html").write_bytes(approved)
    result = scene_builder.compile_project_scenes(cfg, "old", spec)
    assert result["preserved_legacy_output"]
    assert (old / "hf/index.html").read_bytes() == approved
    assert (
        recipe.resolve_project(cfg, "old")["effective"]["identity"]["accent"]
        == "#0000FF"
    )
    assert (
        recipe.resolve_project(cfg, "new")["effective"]["identity"]["accent"]
        != "#0000FF"
    )
    library.write(
        root / "brand-kits/consultorio-elegancia.json",
        {"colors": {"accent": "#FF0000"}},
    )
    scene_builder.compile_project_scenes(cfg, "old", spec)
    assert (
        recipe.resolve_project(cfg, "old")["effective"]["identity"]["accent"]
        == "#0000FF"
    )
    assert (old / "hf/index.html").read_bytes() == approved

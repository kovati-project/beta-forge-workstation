"""
/api/stack/images and /api/services report the image reference a container was
started with (attrs["Config"]["Image"]), not image.tags[0] (#135 / FR-22).

One image id often carries several tags (vllm-openai:latest and :v0.23.0 are
the same digest); tags[0] picks one arbitrarily. The docker client is faked.
What this can NOT prove: the shape of attrs on a real docker daemon.
"""

from types import SimpleNamespace

import docker_fakes

DIGEST = "sha256:" + "ab" * 32


def _container(name, config_image, tags, image_id=DIGEST, status="exited"):
    return SimpleNamespace(
        name=name,
        status=status,
        attrs={"Config": {"Image": config_image}, "Image": image_id},
        image=SimpleNamespace(tags=tags, id=image_id),
    )


def _client(*containers):
    return SimpleNamespace(containers=SimpleNamespace(
        list=lambda all=False, filters=None, sparse=False: docker_fakes.listed(containers, True, sparse),
        get=lambda cid: docker_fakes.by_id(containers, cid)))


def test_stack_images_reports_the_started_reference_not_tags0(api, monkeypatch):
    from api import stack
    c = _container("vllm-embed", "vllm/vllm-openai:v0.23.0",
                   ["vllm/vllm-openai:latest", "vllm/vllm-openai:v0.23.0"])
    monkeypatch.setattr(stack, "docker_client", _client(c))
    r = api.client.get("/api/stack/images")
    assert r.status_code == 200
    (img,) = r.json()["images"]
    assert img["image"] == "vllm/vllm-openai:v0.23.0"
    assert img["digest"] == DIGEST


def test_stack_images_reports_untagged_images(api, monkeypatch):
    from api import stack
    ref = "sha256:" + "cd" * 32
    monkeypatch.setattr(stack, "docker_client", _client(_container("x", ref, [], image_id=ref)))
    (img,) = api.client.get("/api/stack/images").json()["images"]
    assert img["image"] == ref


def test_stack_images_lists_every_container_also_those_sharing_an_image(api, monkeypatch):
    from api import stack
    a = _container("vllm-a", "vllm/vllm-openai:v0.23.0", ["vllm/vllm-openai:v0.23.0"])
    b = _container("vllm-b", "vllm/vllm-openai:latest", ["vllm/vllm-openai:v0.23.0"])
    dup = _container("vllm-c", "vllm/vllm-openai:v0.23.0", ["vllm/vllm-openai:v0.23.0"])
    # docker lists the newest first; the answer is by name, so a recreate moves no row
    monkeypatch.setattr(stack, "docker_client", _client(dup, b, a))
    imgs = api.client.get("/api/stack/images").json()["images"]
    assert [i["service"] for i in imgs] == ["vllm-a", "vllm-b", "vllm-c"]


def test_service_detail_reports_the_started_reference_and_image_id(api, monkeypatch):
    from api import services
    c = _container("vllm-embed", "vllm/vllm-openai:v0.23.0", ["vllm/vllm-openai:latest"])
    monkeypatch.setattr(services, "docker_client", _client(c))
    monkeypatch.setitem(services.SERVICE_MAP, "vllm-embed", "vllm-embed")
    r = api.client.get("/api/services/vllm-embed")
    assert r.status_code == 200
    assert r.json()["image"] == "vllm/vllm-openai:v0.23.0"
    assert r.json()["image_id"] == DIGEST


def test_service_list_reports_the_started_reference(api, monkeypatch):
    from api import services
    c = _container("vllm-embed", "vllm/vllm-openai:v0.23.0", ["vllm/vllm-openai:latest"])
    monkeypatch.setattr(services, "docker_client", _client(c))
    monkeypatch.setitem(services.SERVICE_MAP, "vllm-embed", "vllm-embed")
    r = api.client.get("/api/services")
    assert r.status_code == 200
    assert r.json()["vllm-embed"]["image"] == "vllm/vllm-openai:v0.23.0"

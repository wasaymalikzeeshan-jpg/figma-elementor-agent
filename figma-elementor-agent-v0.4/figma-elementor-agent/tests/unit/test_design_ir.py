import pytest
from pydantic import ValidationError
from backend.design_ir.schema import *

B = Box(x=0, y=0, width=100, height=50)
def node(**kw):
    d = dict(id="n1", figma_id="1:1", type=NodeType.CONTAINER, box=B); d.update(kw); return Node(**d)
def ir(nodes, **kw):
    return DesignIR(project_id="p", source_file_key="k", fidelity=ImportFidelity.STRUCTURED, nodes=nodes, **kw)

def test_valid_tree(): assert len(ir([node(), node(id="n2", parent_id="n1")]).children("n1")) == 1
def test_duplicate_ids(): 
    with pytest.raises(ValidationError): ir([node(), node()])
def test_unknown_parent():
    with pytest.raises(ValidationError): ir([node(parent_id="ghost")])
def test_text_requires_payload():
    with pytest.raises(ValidationError): node(type=NodeType.TEXT)
def test_image_requires_asset():
    with pytest.raises(ValidationError): node(type=NodeType.IMAGE)
def test_unknown_asset():
    with pytest.raises(ValidationError): ir([node(type=NodeType.IMAGE, asset_ref="a9")])
def test_instance_requires_component():
    with pytest.raises(ValidationError): node(type=NodeType.INSTANCE)
def test_bad_color():
    with pytest.raises(ValidationError): Fill(color="red")
def test_confidence_bounds():
    with pytest.raises(ValidationError): node(confidence=1.5)
def test_visual_only_cannot_claim_layers():
    with pytest.raises(ValidationError):
        DesignIR(project_id="p", source_file_key="k", fidelity=ImportFidelity.VISUAL_ONLY,
                 nodes=[node(), node(id="n2", parent_id="n1")])

"""Synthetic profile events exercise refusal rules, not CUDA performance."""
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from citylens_vision.detectors import verify_cuda_execution


@pytest.mark.parametrize('operator,size,allow,passes',[
    ('Shape',32,True,True),('Shape',32,False,False),
    ('Conv',32,True,False),('MatMul',32,True,False),('Gather',100000,True,False)])
def test_cpu_metadata_exception_is_explicit_and_bounded(tmp_path,operator,size,allow,passes):
    profile=tmp_path/'profile.json'
    profile.write_text(json.dumps([
        {'cat':'Node','args':{'provider':'CUDAExecutionProvider','op_name':'Conv','output_size':'1024'}},
        {'cat':'Node','args':{'provider':'CPUExecutionProvider','op_name':operator,'output_size':str(size)}}]))
    session=SimpleNamespace(_needs_cuda_proof=True,_allow_cpu_shapes=allow,end_profiling=lambda:str(profile))
    if passes:
        verify_cuda_execution(session)
        assert session.cuda_proof['CUDAExecutionProvider']==1
    else:
        with pytest.raises(RuntimeError):verify_cuda_execution(session)

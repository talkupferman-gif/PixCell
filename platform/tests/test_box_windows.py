import sqlite3
from PIL import Image
import pytest
from annotator_platform.workers.box_windows import infer


def test_overlapping_and_padded_windows_recover_after_interrupt(tmp_path):
    class Slide:
        def read_region(self,xy,level,size):
            assert level==0 and max(size)<=1024
            return Image.new("RGB",size)

    class Detector:
        def __init__(self):
            self.calls=0

        def predict(self,image):
            assert image.size==(1024,1024)
            self.calls+=1
            if self.calls==1:
                return [([75,20,95,45],.95),([78,20,98,45],.93),([500,500,520,520],.9)]
            if self.calls==2:
                raise RuntimeError("interrupted")
            if self.calls==3:
                return [([25,20,45,45],.91)]
            return []

    tiles=[("left",(0,0,100,80)),("right",(50,0,100,80)),("empty",(150,0,50,80))]
    detector=Detector()
    path=tmp_path/"boxes.sqlite"
    with pytest.raises(RuntimeError,match="interrupted"):
        infer(Slide(),detector,tiles,path)
    with sqlite3.connect(path) as db:
        assert db.execute("select tile from completed").fetchall()==[("left",)]
    infer(Slide(),detector,tiles,path)
    with sqlite3.connect(path) as db:
        assert db.execute("select count(*) from raw").fetchone()==(3,)
        assert db.execute("select count(*) from spatial").fetchone()==(2,)
        assert db.execute("select count(*) from completed").fetchone()==(3,)
        before=db.execute("select id from spatial order by id").fetchall()
    infer(Slide(),detector,tiles,path)
    assert detector.calls==4
    with sqlite3.connect(path) as db:
        assert db.execute("select id from spatial order by id").fetchall()==before


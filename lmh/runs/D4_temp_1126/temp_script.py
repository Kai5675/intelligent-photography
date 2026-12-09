# 临时试拍脚本：在受限环境里做一次试拍 + 一次正式提交
print("临时脚本开始")
r1 = preview("D4_temp_1126", {"name": "tilt", "value": 5, "unit": "degree"})
print("试拍 tilt:", r1.get("pose"))
r2 = step({"name": "truck", "value": 0.5, "unit": "scene_unit"}, "D4_temp_1126")
print("提交 truck:", r2.get("pose"))
print("临时脚本结束")

"""记忆、上下文和检查点共用的 JSON 编解码规则。"""

import json

# 不排序，保持请求和记忆的原始键顺序；检查点哈希另用稳定排序编码。
compact_json = json.JSONEncoder(ensure_ascii=False, separators=(",", ":")).encode


def unique_object(pairs):
    """拒绝重复 JSON 字段。

    参数：
        pairs: JSON 对象键值对。
    返回值：
        唯一字段字典。
    异常：
        ValueError: 字段重复。
    """
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("检查点字段重复")
        result[key] = value
    return result

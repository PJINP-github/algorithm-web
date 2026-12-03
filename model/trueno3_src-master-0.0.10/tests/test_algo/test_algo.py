"""
测试也可本地运行 2种方式
1. 项目根目录运行pytest
2.  cd到 tests/test_algo 再运行如下指令
    pytest -v test_algo.py --cov --cov-config=.coveragerc_algo --durations=3 --continue-on-collection-errors
"""
import os
import json
import base64
import pytest
import requests


# 测试结果集
expected_result = {
    "isolator_glkg@192.168.1.61_4_20230914100711.jpg": {"desc": "隔离开关状态识别: 合", "value": '"2"'},
    "isolator_glkg@192.168.1.84_13_20230914111834.jpg": {"desc": "隔离开关状态识别: 合", "value": '"2"'},
    "isolator_glkg@DZ_0020_normal_000045.jpg": {"desc": "隔离开关状态识别: 合", "value": '"2"'},
    "meter_tgywj@1.jpg": {"desc": "套管指针油位计读数: 7.95", "value": '7.95'},
    "meter_txj_ywj@ywj_20240914_104212_988977.jpg": {"desc": "调相机油位计读数: 138", "value": '1'},
    "car_plate@1.jpg": {"desc": "车牌识别: 粤AD01163", "value": '1'},
    "meter_yzty_dw@yztyb.png":{"desc": "有载调压挡位表读数: 9a", "value": '9a'}
    # 需要验证的从此处往后加  ability@测试图片: {desc: 结果描述  value: 结果}
}

input_parameter = {
    "isolator_glkg": {
        "marks": [
            {
                'type': 'float_coord_pair',
                'value': -0.1,
                'point': [1298, 1472],
            },
            {
                'type': 'float_coord_pair',
                'value': 0.0,
                'point': [1250, 1383],
            },
            {
                'type': 'float_coord_pair',
                'value': 0.2,
                'point': [1280, 1175],
            },
            {
                'type': 'float_coord_pair',
                'value': 0.4,
                'point': [1444, 1068],
            },
            {
                'type': 'float_coord_pair',
                'value': 0.6,
                'point': [1609, 1153],
            },
            {
                'type': 'float_coord_pair',
                'value': 0.8,
                'point': [1638, 1355],
            },
            {
                'type': 'float_coord_pair',
                'value': 0.9,
                'point': [1590, 1446],
            },
        ]
    },
    "meter_tgywj": {
        "roi": [
            {
                'type': 'rectangle',
                'points': [100, 200, 0, 0, 1310, 1075, 0, 0],
                'usage': 'analyze',
            }
        ],
        "on_intersection_output": [
            {
                "type": "polygon",
                "points": [10, 10, 100, 10, 100, 100, 10, 100],
                "usage": "analyze"
            },
            {
                "type": "polygon",
                "points": [10, 10, 1910, 10, 1910, 1070, 10, 1070],
                "usage": "analyze"
            }
        ],
    },
    "meter_yzty_dw":{
        'marks': [
            {
                'type': 'float_coord_pair',
                'value': 1.00,
            },
            {
                'type': 'float_coord_pair',
                'value': 2.00,
            },
            {
                'type': 'float_coord_pair',
                'value': 3.00,
            },
            {
                'type': 'float_coord_pair',
                'value': 4.00,
            },
            {
                'type': 'float_coord_pair',
                'value': 5.00,
            },
            {
                'type': 'float_coord_pair',
                'value': 6.00,
            },
            {
                'type': 'float_coord_pair',
                'value': 7.00
            },
            {
                'type': 'float_coord_pair',
                'value': 8.00,
            },
            {
                'type': 'float_coord_pair',
                'value': 8.50,
            },
            {
                'type': 'float_coord_pair',
                'value': 9.00,
            },
            {
                'type': 'float_coord_pair',
                'value': 9.50,
            },
            {
                'type': 'float_coord_pair',
                'value': 10.00,
            },
            {
                'type': 'float_coord_pair',
                'value': 11.00
            },
            {
                'type': 'float_coord_pair',
                'value': 12.00
            },
            {
                'type': 'float_coord_pair',
                'value': 13.0,
            },
            {
                'type': 'float_coord_pair',
                'value': 14.00,
            },
            {
                'type': 'float_coord_pair',
                'value': 15.00,
            },
            {
                'type': 'float_coord_pair',
                'value': 16.00,
            },
            {
                'type': 'float_coord_pair',
                'value': 17.00,
            },

        ]
    },
    'meter_txj_ywj': {
    }
}


def input_data(typeList: list, imageRecTypeName: str, image_path: str, index: str):
    with open(image_path, 'rb') as fp:
        img_data = fp.read()
    b64str = base64.b64encode(img_data).decode('utf-8')

    parameter = {
        imageRecTypeName: input_parameter[imageRecTypeName]
    }

    data = {
        'objectID': index,
        'funID': imageRecTypeName,
        'imageUrl': b64str,
        'imageNormalUrl': '',
        'parameter': parameter

    }

    return data


# 准备测试数据 
def prepare_data():
    prepare_list = []
    test_pic_path = "/shared/gitlabcicd_trueno3/test_pic"
    rec_types = os.listdir(test_pic_path)

    task_id = 0
    for rt in rec_types:
        for img_name in os.listdir(os.path.join(test_pic_path, rt)):
            img_path = os.path.join(test_pic_path, rt, img_name)
            item = rt + "@" + img_name
            try:
                desc = expected_result[item]['desc']
                value = expected_result[item]['value']
            except KeyError:
                raise KeyError("rec_type: ", rt, ", img_name: ", img_name, "请将预期结果添加到expected_result结果集中")
            data = input_data(rec_types, rt, img_path, str(task_id))

            prepare_list.append((rt, img_name, data, (desc, value)))

            task_id += 1
    return prepare_list


# 同步分析接口
def analyse_pic(rt, img_name, data):
    response = requests.post('http://localhost:20011/AICalibration/AnalyzeObject', json=data)
    ret = json.loads(response.text)['data']
    ret['resImageBase64'] = ''
    desc = ret.get('desc')
    value = ret.get('value')
    return desc, value


# 参数化测试，数据为每次测试的输入和预期输出
@pytest.mark.parametrize("rt, img_name, data, expected", prepare_data())
def test_algo(rt, img_name, data, expected):
    result = analyse_pic(rt, img_name, data)
    assert (rt, img_name, result) == (rt, img_name, expected)


if __name__ == '__main__':
    prepare_list = prepare_data()
    for item in prepare_list:
        rt, img_name, data, _ = item
        print(analyse_pic(rt, img_name, data), "\n")

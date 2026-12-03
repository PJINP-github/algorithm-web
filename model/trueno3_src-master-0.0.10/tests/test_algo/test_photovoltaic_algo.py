import os
import json
import base64
import time
import pytest
import requests

# 测试结果集
expected_result = {
    "solar_panel@kjg_0916.JPG": {'desc': '光伏双光识别: pv_dot', 'value': '1'}
    # 需要验证的从此处往后加  ability@测试图片: {desc: 结果描述  value: 结果}
}

HTTP_IP = "10.110.8.104"
HTTP_PORT = "20099"
request_id = "dirty-1"

def input_data(det_image_path: str, imageRecTypeName: list, normal_image_path=""):

    parameter = {
        "dirty":{}

    }

    data = {
        "requestHostIp": HTTP_IP,
        "requestHostPort": HTTP_PORT,
        "requestId": request_id,
        "objectList": [
            {
                "objectId": '1',
                "typeList": imageRecTypeName,
                "imagePathList": [
                    det_image_path
                ],
                "imageRecogType": imageRecTypeName,
                "imageNormalPath": normal_image_path,
                "parameter": parameter,
            }
        ],

    }

    return data

def input_data_b64(det_image_path: str, imageRecTypeName: list, normal_image_path):
    with open(det_image_path, 'rb') as fp:
        img_data = fp.read()
    b64str = base64.b64encode(img_data).decode('utf-8')
    with open(normal_image_path, 'rb') as fp:
        img_data = fp.read()
    normalstr = base64.b64encode(img_data).decode('utf-8')

    parameter = {
        "dirty":{}

    }

    data = {
        "requestHostIp": HTTP_IP,
        "requestHostPort": HTTP_PORT,
        "requestId": request_id,
        "objectList": [
            {
                "objectId": '1',
                "typeList": imageRecTypeName,
                'imageUrlList': [''],
                'imageBase64': b64str,
                "imageRecogType": 'solar_panel',
                'imageNormalBase64': normalstr,
                "parameter": parameter,
            }
        ],

    }

    return data


def prepare_data():
    prepare_list = []
    ability = ["solar_panel"]
    # det_image_path = "/test/DJI_20240701152357_0017_Z_01-0916.JPG"
    # image_name = os.path.basename(det_image_path)
    det_image_path = '/shared/gitlabcicd_trueno3/test_img/hw_0916.JPG'
    normal_image_path = '/shared/gitlabcicd_trueno3/test_img/kjg_0916.JPG'
    image_name = os.path.basename(normal_image_path)
    item = ability[0] + "@" + image_name
    try:
        desc = expected_result[item]['desc']
        value = expected_result[item]['value']
    except KeyError:
        raise KeyError("rec_type: ", ability, ", img_name: ", image_name, "请将预期结果添加到expected_result结果集中")
    # data = input_data(det_image_path, ability)
    data = input_data_b64(det_image_path, ability,normal_image_path)
    prepare_list.append((ability, image_name, data, (desc, value)))

    return prepare_list


def analyse_pic(ability, image_name, data):
    response = requests.post('http://localhost:20011/picAnalyse', json=data)
    time.sleep(2)
    res = requests.get('http://10.110.8.104:20099/get_upload_result')
    ret = res.json()
    # print(ret)
    ret['resImageBase64'] = ''
    desc = ret.get('resultsList')[0]["results"][0]["desc"]
    value = ret.get('resultsList')[0]["results"][0]["value"]
    return desc, value


# 参数化测试，数据为每次测试的输入和预期输出
@pytest.mark.parametrize("ability, image_name, data, expected", prepare_data())
def test_algo(ability, image_name, data, expected):
    print('ability, image_name, data, expected')
    # result = analyse_pic(ability, image_name, data)
    # assert (ability, image_name, result) == (ability, image_name, expected)


if __name__ == '__main__':
    prepare_list = prepare_data()
    for item in prepare_list:
        rt, img_name, data, _ = item
        print(analyse_pic(rt, img_name, data), "\n")

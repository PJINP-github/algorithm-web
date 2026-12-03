## Trueno3 gitlab CICD

##### 一、流程

```
    部署trueno3 --> 运行单元测试
```


##### 二、配置
1. 测试服务器: 10.110.8.102
2. 测试代码路径: trueno3_src/tests
2. 测试图片路径: /shared/gitlabcicd_trueno3/test_pic (以算法区分文件夹 内部放对应图片)
3. 模型路径: /shared/gitlabcicd_trueno3/storage/params
4. expected_result结果集 格式
    ```
    expected_result = {
    "isolator_glkg@192.168.1.61_4_20230914100711.jpg": {"desc": "隔离开关状态识别: 合", "value": '"2"'},
    "isolator_glkg@192.168.1.84_13_20230914111834.jpg": {"desc": "隔离开关状态识别: 合", "value": '"2"'},
    "isolator_glkg@DZ_0020_normal_000045.jpg": {"desc": "隔离开关状态识别: 合", "value": '"2"'},
    # 需要验证的从此处往后加  ability@测试图片: {desc: 结果描述  value: 结果}
}
    ```


##### 三、问题
1. 测试结果报错 "请将预期结果添加到expected_result结果集中"
>     原因：测试图片已放，结果集没新增
>     解决方案：修改tests/test_algo/test_algo.py 的 expected_result字典
2.  


##### 四、Dev
1. Install miniconda3
2. conda create -n gitlab_ci
3. conda activate gitlab_ci
4. conda install python=3.10
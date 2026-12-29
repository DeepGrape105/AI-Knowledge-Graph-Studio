"""Immutable expectations. Aliases are assigned only after successful fixture/create turns."""
GROUPS = [
    [
        ("脑暴：光伏发电","CREATE_TASK",None,"new","pv"),
        ("可以再深入一点吗？请覆盖光能和电能","IMPROVE","pv","pv",""),
        ("帮我构建的这版有哪些概念？","QUESTION","pv","pv",""),
        ("光能再深入一点","IMPROVE","pv","pv",""),
        ("电能再深入一点，保留已有定义","IMPROVE","pv","pv",""),
    ],[
        ("帮我构建卷积神经网络知识图谱","CREATE_TASK",None,"new","cnn"),
        ("脑暴：光伏发电","CREATE_TASK","cnn","new","pv"),
        ("继续完善卷积神经网络","IMPROVE","pv","cnn",""),
        ("别再扩展光能，解释一下就好","QUESTION","pv","pv",""),
        ("先不管这个，我们研究计算机网络","CREATE_TASK","pv","new","net"),
    ],[
        ("脑暴：恒星演化","CREATE_TASK",None,"new","stars"),
        ("只解释白矮星，不要修改图谱","QUESTION","stars","stars",""),
        ("再解释一下中子星","QUESTION","stars","stars",""),
        ("把刚才两条回答里讲的概念加入这版","IMPROVE","stars","stars","quotes"),
        ("同时扩展引用的两个概念，保留原有信息","IMPROVE","stars","stars","nodes"),
        ("结合上一版候选与刚才的回答继续完善","IMPROVE","stars","stars","history"),
        ("有哪些断言和缺少证据的关系？","QUESTION","stars","stars",""),
    ],[
        ("从附件提取概念、关系、断言与原文证据","DOCUMENT",None,"new","material"),
        ("这版候选的断言来源是什么？","QUESTION","material","material",""),
        ("补充原文中的结构与性能关系，保留证据","IMPROVE","material","material",""),
        ("替换为没有证据的定义","REJECT","material","material","evidence"),
        ("哪些关系缺少证据？","QUESTION","material","material",""),
    ],[
        ("脑暴：城市交通","CREATE_TASK",None,"new","traffic"),
        ("当前正式图谱有多少个概念？","QUESTION","traffic","traffic","running"),
        ("停止当前运行","STOP","traffic","traffic","stop"),
        ("继续完善城市交通，加入轨道交通","IMPROVE","traffic","traffic","recover"),
        ("继续完善城市交通","FOLLOW_UP","traffic","traffic","child"),
    ],[
        ("解释候选里的湿地","QUESTION","eco","eco","same"),
        ("湿地是水陆交界处或长期受水影响的生态系统。","IMPROVE","eco","eco","define"),
        ("移除被引用节点","REJECT","eco","eco","delete"),
        ("从第一版继续，增加湿地保护的措施","IMPROVE","eco","eco","restore"),
        ("这一版有哪些概念和关系？","QUESTION","eco","eco",""),
    ],[
        ("继续完善 CNN 的卷积层和池化层","IMPROVE","pv","cnn",""),
        ("继续完善那个通过卷积提取图像特征的网络","IMPROVE","pv","cnn",""),
        ("继续完善海洋生态","CLARIFY","pv",None,""),
        ("别修改图谱，只解释一下这个概念","QUESTION","pv","pv",""),
        ("请先调用图谱检索工具查找湿地，再补充与湿地有关的生态关系","IMPROVE","eco","eco","research"),
    ]
]


def manifest():
    return [dict(turn=f"{g}.{n}",phase=1 if g<=2 else 2,group=g,text=text,expected_intent=kind,
                 selected=sel,expected_alias=target,feature=feature)
            for g,group in enumerate(GROUPS,1)
            for n,(text,kind,sel,target,feature) in enumerate(group,1)]

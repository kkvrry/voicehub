/**
 * 「设计音色」这一组的名字，**只有一处**：后端 `app/domain/placement.py` 的
 * `DESIGN_DIR`。界面拿它给子树里那个节点换一枚标记（它不是平台分类，是多出来的一组），
 * 别在这里另写一份判断（比如"包含设计两个字"）。
 */
export const designDir = '设计音色'

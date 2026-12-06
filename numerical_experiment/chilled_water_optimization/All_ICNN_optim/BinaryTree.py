from collections import deque


# 二叉树类
class BTree(object):

    # 初始化
    def __init__(self, data=None, left=None, right=None):
        self.data = data  # 数据域
        self.left = left  # 左子树
        self.right = right  # 右子树

    # 前序遍历
    def preorder(self):

        if self.data is not None:
            print(self.data, end=' ')
        if self.left is not None:
            self.left.preorder()
        if self.right is not None:
            self.right.preorder()

    # 中序遍历
    def inorder(self):

        if self.left is not None:
            self.left.inorder()
        if self.data is not None:
            print(self.data, end=' ')
        if self.right is not None:
            self.right.inorder()

    # 后序遍历
    def postorder(self):

        if self.left is not None:
            self.left.postorder()
        if self.right is not None:
            self.right.postorder()
        if self.data is not None:
            print(self.data, end=' ')


def generate_in_preorder(tree, height):
    if height > 0:
        if tree.left is None:
            tree.left = BTree(0)
            generate_in_preorder(tree.left, height - 1)
        if tree.right is None:
            tree.right = BTree(1)
            generate_in_preorder(tree.right, height - 1)
    else:
        return tree


def generate_in_preorder_(BoolTree, height):
    if height > 0:
        if BoolTree.left is None:
            BoolTree.left = BTree(False)
            generate_in_preorder_(BoolTree.left, height - 1)
        if BoolTree.right is None:
            BoolTree.right = BTree(False)
            generate_in_preorder_(BoolTree.right, height - 1)
    else:
        return BoolTree


def generate_in_preorder_Dura(duraTree, height, mdt_steps):
    """
    生成用于启停持续时间记录的二叉树。

    设计假设：
    - duration 的负值表示关机持续时长，正值表示开机持续时长。
    - 初始 duration 取 -mdt_steps，表示“已关机 mdt_steps 时间步”，
      这样在约束判断中可直接允许开机（-duration >= mdt_steps）。

    Args:
        duraTree: 根节点（BTree）。
        height: 树高度。
        mdt_steps: 最小停机时间步（MDT），用于初始化节点值。
    """
    if height > 0:
        if duraTree.left is None:
            duraTree.left = BTree(-mdt_steps)
            generate_in_preorder_Dura(duraTree.left, height - 1, mdt_steps)
        if duraTree.right is None:
            duraTree.right = BTree(-mdt_steps)
            generate_in_preorder_Dura(duraTree.right, height - 1, mdt_steps)
    else:
        return duraTree


def dfs(tree, BoolTree, height, queue):
    queue.append(tree.data)
    BoolTree.data = True
    if height > 0:
        if tree.left is not None and not BoolTree.left.data:
            dfs(tree.left, BoolTree.left, height - 1, queue)
            queue.pop()
        if tree.right is not None and not BoolTree.right.data:
            dfs(tree.right, BoolTree.right, height - 1, queue)
            queue.pop()
    else:
        print(queue)
        print()
        return


if __name__ == "__main__":
    # 构造二叉树, BOTTOM-UP METHOD
    right_tree = BTree(6)
    right_tree.left = BTree(2)
    right_tree.right = BTree(4)

    left_tree = BTree(5)
    left_tree.left = BTree(1)
    left_tree.right = BTree(3)

    tree = BTree(11)
    tree.left = left_tree
    tree.right = right_tree

    left_tree = BTree(7)
    left_tree.left = BTree(3)
    left_tree.right = BTree(4)

    right_tree = tree  # 增加新的变量
    tree = BTree(18)
    tree.left = left_tree
    tree.right = right_tree

    print('先序遍历为:')
    tree.preorder()
    print()

    print('中序遍历为:')
    tree.inorder()
    print()

    print('后序遍历为:')
    tree.postorder()
    print()

    tree = BTree(0)
    BoolTree = BTree(False)
    generate_in_preorder(tree, 3)
    generate_in_preorder_(BoolTree, 3)

    que = deque()
    dfs(tree, BoolTree, 3, que)

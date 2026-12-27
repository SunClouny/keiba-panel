import unittest
from bets import expand, settle
class BetsTest(unittest.TestCase):
    def test_box(self):
        self.assertEqual(len(expand('3連単','BOX',[[1,2,3,4]])),24)
        self.assertEqual(len(expand('3連複','BOX',[[1,2,3,4]])),4)
    def test_formation_dedup(self):
        self.assertEqual(expand('馬連','フォーメーション',[[1,2],[1,2,3]]),[(1,2),(1,3),(2,3)])
        self.assertEqual(expand('馬単','フォーメーション',[[1,2],[1,2]]),[(1,2),(2,1)])
    def test_nagashi(self):
        self.assertEqual(len(expand('3連単','流し',[[1],[2,3,4]])),6)
        self.assertEqual(len(expand('3連複','流し',[[1],[2,3,4]])),3)
        with self.assertRaises(ValueError): expand('馬連','流し',[[1],[1,2]])
    def test_frame(self):
        self.assertEqual(expand('枠連','通常',[[1],[1]]),[(1,1)])
        with self.assertRaises(ValueError): expand('馬連','通常',[[1],[1]])
    def test_settle(self):
        res={'1-2':{'status':'hit','amount':550},'1-3':{'status':'refund','amount':100},'2-3':{'status':'hit','amount':210}}
        items=settle([(1,2),(1,3),(2,3),(2,4)],res,300)
        self.assertEqual([x['personal'] for x in items],[1650,300,630,0])
        self.assertEqual([x['status'] for x in items],['hit','refund','hit','miss'])
        self.assertIsNone(settle([(1,2)],res,None)[0]['personal'])
    def test_invalid(self):
        for g in [[[19]],[[0]],[[1,1]]]:
            with self.assertRaises(ValueError): expand('単勝','BOX',g)
if __name__=='__main__': unittest.main()

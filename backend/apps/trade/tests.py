from django.contrib.auth import get_user_model
from rest_framework.test import APITestCase

from goods.models import Category, Product
from .models import Order, Review


class MarketplacePermissionsTests(APITestCase):
    def setUp(self):
        users = get_user_model().objects
        self.buyer = users.create(username='buyer', mobile='13800000000')
        self.seller = users.create(username='seller', mobile='13800000001')
        self.other = users.create(username='other', mobile='13800000002')
        self.product = Product.objects.create(
            owner=self.seller, category=Category.objects.create(name='书籍'),
            title='旧书', price=20, status='onsale'
        )
        self.goods = f'/api/goods/list/{self.product.pk}/'

    def test_product_owner_only(self):
        self.client.force_authenticate(self.other)
        self.assertEqual(self.client.get(self.goods).status_code, 200)
        self.assertEqual(self.client.patch(self.goods, {'title': '改名'}).status_code, 403)
        self.assertEqual(self.client.delete(self.goods).status_code, 403)
        self.assertEqual(self.client.post(self.goods + 'change_status/', {'status': 'off'}).status_code, 403)
        self.client.force_authenticate(self.seller)
        self.assertEqual(self.client.patch(self.goods, {'title': '新标题'}).status_code, 200)
        self.product.refresh_from_db()
        self.assertEqual(self.product.status, 'audit')
        self.assertEqual(self.product.owner, self.seller)

    def create_order(self):
        self.client.force_authenticate(self.buyer)
        response = self.client.post('/api/trade/orders/', {
            'product_id': self.product.pk, 'address': {'receiver': '买家'}
        }, format='json')
        self.assertEqual(response.status_code, 201, response.data)
        return f"/api/trade/orders/{response.data['id']}/"

    def test_order_roles_and_refund(self):
        order = self.create_order()
        self.client.force_authenticate(self.seller)
        self.assertEqual(self.client.post(order + 'pay/').status_code, 403)
        self.assertEqual(self.client.delete(order).status_code, 405)
        self.client.force_authenticate(self.buyer)
        self.assertEqual(self.client.post(order + 'apply_refund/', {'reason': '取消'}).status_code, 400)
        self.assertEqual(self.client.post(order + 'pay/').status_code, 200)
        self.assertEqual(self.client.post(order + 'pay/').status_code, 400)
        self.assertEqual(self.client.post(order + 'ship/').status_code, 403)
        self.client.force_authenticate(self.seller)
        self.assertEqual(self.client.post(order + 'apply_refund/', {'reason': '取消'}).status_code, 403)
        self.assertEqual(self.client.post(order + 'ship/').status_code, 200)
        self.client.force_authenticate(self.buyer)
        self.assertEqual(self.client.post(order + 'apply_refund/', {'reason': '取消'}).status_code, 200)
        self.assertEqual(self.client.post(order + 'handle_refund/', {'action': 'agree'}).status_code, 403)
        self.client.force_authenticate(self.seller)
        self.assertEqual(self.client.post(order + 'apply_arbitration/').status_code, 403)
        self.assertEqual(self.client.post(order + 'handle_refund/', {'action': 'agree'}).status_code, 200)
        self.product.refresh_from_db()
        self.assertEqual(self.product.status, 'onsale')
        self.assertEqual(Order.objects.get().status, 'closed')

    def test_review_access(self):
        order = self.create_order()
        self.client.post(order + 'pay/')
        self.client.post(order + 'receive/')
        response = self.client.post('/api/trade/reviews/', {
            'order': Order.objects.get().pk, 'buyer_score': 5, 'buyer_comment': '很好'
        })
        self.assertEqual(response.status_code, 201, response.data)
        review = f'/api/trade/reviews/{Review.objects.get().pk}/'
        self.client.force_authenticate(self.other)
        self.assertEqual(self.client.get(review).status_code, 404)
        self.assertEqual(self.client.delete(review).status_code, 405)
        self.client.force_authenticate(self.seller)
        self.assertEqual(self.client.patch(review, {'buyer_score': 1}).status_code, 405)
        self.assertEqual(self.client.post(review + 'append_review/', {'content': '追评'}).status_code, 404)
        self.client.force_authenticate(self.buyer)
        self.assertEqual(self.client.post(review + 'append_review/', {'content': '追评'}).status_code, 200)
        self.assertEqual(self.client.post(review + 'append_review/', {'content': '重复'}).status_code, 400)

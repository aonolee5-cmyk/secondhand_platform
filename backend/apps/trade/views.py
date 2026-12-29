from django.db import IntegrityError, transaction
from django.db.models import Q
from rest_framework import viewsets, status, permissions
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.permissions import IsAuthenticated
from .models import CartItem, Order, Review, Favorite
from .serializers import CartSerializer, OrderSerializer, ReviewSerializer, FavoriteSerializer
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied, ValidationError
from users.services import CreditService
from goods.models import Product
from datetime import datetime
import random


class OrderViewSet(viewsets.ModelViewSet):
    """
    订单视图集
    """
    http_method_names = ['get', 'post', 'head', 'options']
    queryset = Order.objects.all()
    serializer_class = OrderSerializer
    permission_classes = [IsAuthenticated] 

    def get_queryset(self):
        user = self.request.user
        orders = Order.objects.filter(Q(buyer=user) | Q(seller=user)).order_by('-create_time')
        if self.action in ('list', 'retrieve'):
            return orders.select_related('buyer', 'seller', 'product', 'review')
        return orders.select_for_update()

    def transition_order(self, role, *allowed_states):
        order = self.get_object()
        if getattr(order, role + '_id') != self.request.user.pk:
            raise PermissionDenied('无权操作此订单')
        if order.status not in allowed_states:
            raise ValidationError({'detail': '当前订单状态不允许此操作'})
        return order
    
    @transaction.atomic 
    def create(self, request, *args, **kwargs):
        """统一的下单逻辑"""
        user = request.user
        product_id = request.data.get('product_id') 
        address_info = request.data.get('address') 

        if not product_id or not address_info:
            return Response({'detail': '商品ID和地址信息不能为空'}, status=400)

        try:
            # 锁定商品，防止并发
            product = Product.objects.select_for_update().get(id=product_id)
        except (Product.DoesNotExist, ValueError):
            return Response({'detail': '商品不存在'}, status=400)

        if product.status != 'onsale':
            return Response({'detail': '商品已被他人抢走或已下架'}, status=400)
        if product.owner == user:
            return Response({'detail': '不能购买自己的宝贝'}, status=400)

        # 生成唯一订单号
        order_sn = f"{datetime.now().strftime('%Y%m%d%H%M%S')}{user.id}{random.randint(10,99)}"

        order = Order.objects.create(
            order_sn=order_sn,
            buyer=user,
            seller=product.owner,
            product=product,
            total_amount=product.price,
            receiver_info=address_info
        )

        # 修改状态为锁定
        product.status = 'locked'
        product.save()

        # 联动：清理购物车
        CartItem.objects.filter(user=user, product=product).delete()

        serializer = self.get_serializer(order)
        return Response(serializer.data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=['post'])
    @transaction.atomic
    def pay(self, request, pk=None):
        """模拟支付"""
        order = self.transition_order('buyer', 'unpaid')
        order.status = 'paid'
        order.pay_time = timezone.now()
        order.save(update_fields=['status', 'pay_time'])
        return Response({'status': '支付成功', 'order_sn': order.order_sn})

    @action(detail=True, methods=['post'])
    @transaction.atomic
    def receive(self, request, pk=None):
        """确认收货"""
        order = self.transition_order('buyer', 'paid', 'shipped')
        order.status = 'received'
        order.save()
        CreditService.update_score(order.buyer, 3, '完成一笔交易', 'trade_done')
        return Response({'status': '已确认收货'})

    @action(detail=True, methods=['post'])
    @transaction.atomic
    def ship(self, request, pk=None):
        """卖家发货"""
        order = self.transition_order('seller', 'paid')
        order.status = 'shipped'
        order.save()
        return Response({'status': '发货成功'})

    @action(detail=True, methods=['post'])
    @transaction.atomic
    def apply_refund(self, request, pk=None):
        """申请退款"""
        order = self.transition_order('buyer', 'paid', 'shipped')
        reason = request.data.get('reason')
        if not isinstance(reason, str) or not reason.strip() or len(reason) > 255:
            raise ValidationError({'detail': '请填写退款原因，最多255字'})
        order.status = 'dispute'
        order.refund_reason = reason
        order.save()
        return Response({'status': '退款申请已提交'})

    @action(detail=True, methods=['post'])
    @transaction.atomic
    def handle_refund(self, request, pk=None):
        """处理退款"""
        order = self.transition_order('seller', 'dispute')
        action_type = request.data.get('action')
        if action_type == 'agree':
            order.status = 'closed'
            order.save()
            Product.objects.filter(pk=order.product_id, status='locked').update(status='onsale')
            return Response({'status': '已同意退款'})
        if action_type != 'reject':
            raise ValidationError({'detail': '无效的退款操作'})
        return Response({'status': '卖家已拒绝'})

    @action(detail=True, methods=['post'])
    @transaction.atomic
    def apply_arbitration(self, request, pk=None):
        """仲裁"""
        order = self.transition_order('buyer', 'dispute')
        order.status = 'arbitrating'
        order.save()
        return Response({'status': '已提请仲裁'})


class ReviewViewSet(viewsets.ModelViewSet):
    """
    评价视图：逻辑已精简，统一使用 CreditService
    """
    queryset = Review.objects.all()
    serializer_class = ReviewSerializer
    permission_classes = [permissions.IsAuthenticated]

    http_method_names = ['get', 'post', 'head', 'options']

    def get_queryset(self):
        reviews = Review.objects.select_related('order')
        if self.action == 'append_review':
            return Review.objects.select_for_update().filter(order__buyer=self.request.user)
        return reviews.filter(Q(order__buyer=self.request.user) | Q(order__seller=self.request.user))

    @transaction.atomic  # 确保评价存入和扣分操作要么同时成功，要么同时失败
    def perform_create(self, serializer):
        order = Order.objects.select_for_update().get(pk=serializer.validated_data['order'].pk)
        if order.buyer_id != self.request.user.pk:
            raise PermissionDenied("只能评价自己购买的订单")
        if order.status not in ('shipped', 'received', 'paid'):
            raise ValidationError("订单尚未完成，暂不能评价")
        try:
            review = serializer.save(order=order)
        except IntegrityError:
            raise ValidationError("该订单已经评价过了，请勿重复提交")
        CreditService.update_score(order.buyer, 4, '完成交易评价', 'review_done')
        if review.buyer_score == 5:
            CreditService.update_score(order.seller, 2, f'来自买家 {order.buyer.username} 的五星好评', 'trade_done')
        elif review.buyer_score == 1:
            CreditService.update_score(order.seller, -10, f'来自买家 {order.buyer.username} 的一星差评', 'penalty')
        if order.status != 'received':
            order.status = 'received'
            order.save(update_fields=['status'])

    @action(detail=True, methods=['post'])
    @transaction.atomic
    def append_review(self, request, pk=None):
        """追加评价逻辑"""
        review = self.get_object()
        content = request.data.get('content')
        
        if not isinstance(content, str) or not content.strip():
            return Response({'detail': '请输入追评内容'}, status=400)
        
        if review.additional_comment:
            return Response({'detail': '您已进行过追加评价'}, status=400)
            
        review.additional_comment = content
        review.save()
        
        return Response({'status': '追加评价成功'})


class CartViewSet(viewsets.ModelViewSet):
    ''' 购物车视图集 '''
    serializer_class = CartSerializer
    permission_classes = [IsAuthenticated]
    
    def get_queryset(self):
        # 只返回当前登录用户的购物车数据
        return CartItem.objects.filter(user=self.request.user)

    def perform_create(self, serializer):
        # 防止重复添加同一个商品
        product = serializer.validated_data['product']
        if CartItem.objects.filter(user=self.request.user, product=product).exists():
            raise ValidationError("该商品已在购物车中")
        serializer.save(user=self.request.user)


class FavoriteViewSet(viewsets.ModelViewSet):
    """
    收藏视图
    """
    queryset = Favorite.objects.all()
    serializer_class = FavoriteSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        # 只看自己的收藏
        return Favorite.objects.filter(user=self.request.user).order_by('-add_time')
    
    def perform_create(self, serializer):
        # 自动关联当前用户
        serializer.save(user=self.request.user)
    
    
    @action(detail=False, methods=['post'])
    def toggle(self, request):
        product_id = request.data.get('product_id')
        if not product_id:
            return Response({'detail': '缺少商品ID'}, status=400)
        
        # 查找是否存在记录
        fav = Favorite.objects.filter(user=request.user, product_id=product_id).first()
        
        if fav:
            fav.delete()
            return Response({'is_favorite': False, 'detail': '已取消收藏'})
        else:
            Favorite.objects.create(user=request.user, product_id=product_id)
            return Response({'is_favorite': True, 'detail': '已加入收藏夹'})


    @action(detail=False, methods=['get'])
    def check_status(self, request):
        product_id = request.query_params.get('product_id')
        exists = Favorite.objects.filter(user=request.user, product_id=product_id).exists()
        return Response({'is_favorite': exists})
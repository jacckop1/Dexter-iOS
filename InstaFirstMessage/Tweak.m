#import <UIKit/UIKit.h>
#import <objc/runtime.h>
#import <QuartzCore/QuartzCore.h>
#import <math.h>
#import <stdlib.h>

static char kSession;
static const NSTimeInterval kTick=0.15,kIdleLimit=45.0,kRunLimit=1800.0;
static BOOL IsVisible(UIView *v, UIView *root) {
    for (UIView *p=v;p;p=p.superview) { if(p.hidden||p.alpha<0.02)return NO; if(p==root)return YES; } return NO;
}
static UIScrollView *MessageList(UIViewController *vc) {
    if(!vc.isViewLoaded)return nil;
    UIView *root=vc.view;
    NSMutableArray<UIView *> *queue=[NSMutableArray arrayWithObject:root];
    UIScrollView *best=nil; CGFloat bestScore=0;
    while(queue.count) {
        UIView *v=queue.lastObject; [queue removeLastObject];
        if(!IsVisible(v,root))continue;
        if([v isKindOfClass:UIScrollView.class]&&![v isKindOfClass:UITextView.class]) {
            UIScrollView *s=(UIScrollView *)v;
            CGRect r=CGRectIntersection([s convertRect:s.bounds toView:root],root.bounds);
            CGFloat w=CGRectGetWidth(r),h=CGRectGetHeight(r);
            if(!CGRectIsEmpty(r)&&w>=root.bounds.size.width*.45&&h>=100&&s.scrollEnabled) {
                CGFloat score=w*h;
                if([s isKindOfClass:UICollectionView.class]||[s isKindOfClass:UITableView.class])score*=1.5;
                if(s.contentSize.width>s.bounds.size.width*1.5&&s.contentSize.height<=s.bounds.size.height)score*=.1;
                if(score>bestScore){bestScore=score;best=s;}
            }
        }
        [queue addObjectsFromArray:v.subviews];
    }
    return best;
}
static NSInteger IFMMessageItemCount(UIScrollView *s) {
    NSInteger n=0;
    if([s isKindOfClass:UICollectionView.class]) {
        UICollectionView *c=(id)s; for(NSInteger i=0;i<c.numberOfSections;i++)n+=[c numberOfItemsInSection:i];
    }else if([s isKindOfClass:UITableView.class]){
        UITableView *t=(id)s;for(NSInteger i=0;i<t.numberOfSections;i++)n+=[t numberOfRowsInSection:i];
    }else return -1;return n;
}
static BOOL Inverted(UIScrollView *s,UIView *root){
    CGPoint a=[s convertPoint:CGPointZero toView:root],b=[s convertPoint:CGPointMake(0,100) toView:root];return b.y<a.y;
}
static CGFloat Low(UIScrollView *s){return -s.adjustedContentInset.top;}
static CGFloat High(UIScrollView *s){return MAX(Low(s),s.contentSize.height-s.bounds.size.height+s.adjustedContentInset.bottom);}

// Inspect only the visible oldest-edge area; do not read message contents.
static BOOL IFMVisibleLoading(UIScrollView *s, UIView *root) {
    CGRect visible=CGRectIntersection([s convertRect:s.bounds toView:root],root.bounds);
    CGRect band=CGRectMake(CGRectGetMinX(visible),CGRectGetMinY(visible),CGRectGetWidth(visible),MIN(220,CGRectGetHeight(visible)));
    NSMutableArray<UIView *> *queue=[NSMutableArray arrayWithObject:s];
    while(queue.count){
        UIView *v=queue.lastObject;[queue removeLastObject];
        if(!IsVisible(v,root))continue;
        CGRect r=[v convertRect:v.bounds toView:root];
        if(!CGRectIntersectsRect(r,band))continue;
        if([v isKindOfClass:UIActivityIndicatorView.class]&&[(UIActivityIndicatorView *)v isAnimating])return YES;
        NSString *name=NSStringFromClass(v.class).lowercaseString;
        if(([name containsString:@"spinner"]||[name containsString:@"activityindicator"]||[name containsString:@"loadingindicator"])&&v.layer.animationKeys.count)return YES;
        [queue addObjectsFromArray:v.subviews];
    }return NO;
}
static void IFMDescribeMethods(NSMutableString *out,id object){
    if(!object)return;
    for(Class c=[object class];c&&c!=NSObject.class&&c!=UIView.class&&c!=UIViewController.class&&c!=UIScrollView.class;c=class_getSuperclass(c)){
        unsigned int count=0;Method *methods=class_copyMethodList(c,&count);
        NSMutableArray<NSString *> *names=[NSMutableArray array];
        for(unsigned int i=0;i<count;i++){
            NSString *name=NSStringFromSelector(method_getName(methods[i]));NSString *low=name.lowercaseString;
            if([low containsString:@"pagination"]||[low containsString:@"older"]||[low containsString:@"loadmore"]||[low containsString:@"fetchmore"]||[low containsString:@"hasmore"]||[low containsString:@"scrollviewdid"]) [names addObject:name];
        }
        free(methods);
        if(names.count)[out appendFormat:@"%@: %@\n",NSStringFromClass(c),[names componentsJoinedByString:@", "]];
    }
}
// Enumerate method names only, not object contents, credentials, or messages.
static void IFMDescribePaginationClasses(NSMutableString *out){
    unsigned int n=0;Class *classes=objc_copyClassList(&n);NSUInteger emitted=0;
    [out appendString:@"\nPagination class candidates:\n"];
    for(unsigned int i=0;i<n&&emitted<35;i++){
        Class c=classes[i];NSString *name=NSStringFromClass(c),*lower=name.lowercaseString;
        if(![lower containsString:@"direct"]||(![lower containsString:@"thread"]&&![lower containsString:@"message"]&&![lower containsString:@"pagination"]))continue;
        unsigned int count=0;Method *methods=class_copyMethodList(c,&count);
        NSMutableArray<NSString *> *hits=[NSMutableArray array];
        for(unsigned int j=0;j<count&&hits.count<12;j++){
            NSString *sel=NSStringFromSelector(method_getName(methods[j])),*low=sel.lowercaseString;
            if([low containsString:@"pagination"]||[low containsString:@"older"]||[low containsString:@"loadmore"]||[low containsString:@"fetchmore"]||[low containsString:@"hasmore"]||[low containsString:@"history"]||[low containsString:@"cursor"]||[low containsString:@"nextpage"]||[low containsString:@"previouspage"])[hits addObject:sel];
        }
        free(methods);
        if(hits.count){[out appendFormat:@"%@: %@\n",name,[hits componentsJoinedByString:@", "]];emitted++;}
    }
    free(classes);
}
@interface IFMSession:NSObject
@property(nonatomic,weak) UIViewController *controller;
@property(nonatomic,weak) UIScrollView *list;
@property(nonatomic,strong) UIButton *button;
@property(nonatomic,strong) UILabel *status;
@property(nonatomic) BOOL running,visible,reverse,nudging;
@property(nonatomic) NSUInteger generation,changes,nudges;
@property(nonatomic) NSTimeInterval started,lastGrowth,edgeSince,lastMove;
@property(nonatomic) BOOL wasLoading;
@property(nonatomic) CGFloat lastHeight,lastWidth;
@property(nonatomic) NSInteger lastCount;
-(instancetype)initWithController:(UIViewController *)vc;
-(void)layout;
-(void)startOrStop;
-(void)finish:(NSString *)message;
-(void)tick:(NSUInteger)token;
-(void)schedule:(NSUInteger)token delay:(NSTimeInterval)delay;
-(void)pan:(UIPanGestureRecognizer *)pan;
-(void)diagnostics:(UILongPressGestureRecognizer *)gesture;
@end
@implementation IFMSession
-(instancetype)initWithController:(UIViewController *)vc{
    if((self=[super init])){
        _controller=vc;
        _button=[UIButton buttonWithType:UIButtonTypeSystem];
        _button.backgroundColor=UIColor.secondarySystemBackgroundColor;
        _button.tintColor=UIColor.labelColor;
        _button.layer.cornerRadius=20;
        _button.layer.borderWidth=1;
        _button.layer.borderColor=UIColor.separatorColor.CGColor;
        _button.accessibilityLabel=@"Go to oldest messages";
        [_button setImage:[UIImage systemImageNamed:@"arrow.up.to.line"] forState:UIControlStateNormal];
        [_button addTarget:self action:@selector(startOrStop) forControlEvents:UIControlEventTouchUpInside];
        UILongPressGestureRecognizer *hold=[[UILongPressGestureRecognizer alloc]initWithTarget:self action:@selector(diagnostics:)];
        hold.minimumPressDuration=.8;[_button addGestureRecognizer:hold];
        _status=[[UILabel alloc]init];
        _status.font=[UIFont systemFontOfSize:12 weight:UIFontWeightSemibold];
        _status.textAlignment=NSTextAlignmentCenter;
        _status.textColor=UIColor.labelColor;
        _status.backgroundColor=UIColor.secondarySystemBackgroundColor;
        _status.layer.cornerRadius=10;_status.clipsToBounds=YES;
        _status.adjustsFontSizeToFitWidth=YES;_status.minimumScaleFactor=.7;
        _status.userInteractionEnabled=NO;_status.hidden=YES;
    }return self;
}
-(void)layout{
    UIViewController *vc=self.controller;
    if(!self.visible||!vc.isViewLoaded||!vc.view.window)return;
    UIView *root=vc.view;UIScrollView *s=self.running?self.list:MessageList(vc);
    if(!s||!IsVisible(s,root)){self.button.hidden=YES;self.status.hidden=YES;return;}
    CGRect r=CGRectIntersection([s convertRect:s.bounds toView:root],root.bounds);
    r=CGRectIntersection(r,UIEdgeInsetsInsetRect(root.bounds,root.safeAreaInsets));
    if(CGRectIsEmpty(r)||CGRectGetHeight(r)<65){self.button.hidden=YES;return;}
    if(self.button.superview!=root)[root addSubview:self.button];
    if(self.status.superview!=root)[root addSubview:self.status];
    self.button.hidden=NO;
    CGFloat x=CGRectGetMaxX(r)-50,y=CGRectGetMinY(r)+8;
    self.button.frame=CGRectMake(x,y,40,40);
    CGFloat width=MIN(250,MAX(0,x-CGRectGetMinX(r)-12));
    self.status.frame=CGRectMake(x-width+40,y+46,width,28);
    [root bringSubviewToFront:self.status];[root bringSubviewToFront:self.button];
}
-(void)startOrStop{
    if(self.running){[self finish:@"Stopped"];return;}
    UIViewController *vc=self.controller;UIScrollView *s=MessageList(vc);
    if(!self.visible||!s||!vc.view.window)return;
    self.list=s;self.running=YES;self.generation++;
    self.reverse=Inverted(s,vc.view);self.nudging=NO;
    self.started=self.lastGrowth=CACurrentMediaTime();self.edgeSince=0;self.lastMove=0;self.wasLoading=NO;
    self.lastHeight=s.contentSize.height;self.lastWidth=s.bounds.size.width;
    self.lastCount=IFMMessageItemCount(s);self.changes=self.nudges=0;
    [s.panGestureRecognizer addTarget:self action:@selector(pan:)];
    [self.button setImage:[UIImage systemImageNamed:@"stop.fill"] forState:UIControlStateNormal];
    self.button.accessibilityLabel=@"Stop loading older messages";
    self.status.text=@"Loading older messages…";self.status.hidden=NO;
    [self tick:self.generation];
}
-(void)diagnostics:(UILongPressGestureRecognizer *)gesture{
    if(gesture.state!=UIGestureRecognizerStateBegan)return;
    if(self.running)[self finish:@"Stopped for diagnostics"];
    UIViewController *vc=self.controller;UIScrollView *s=MessageList(vc);
    if(!vc||!s||vc.presentedViewController)return;
    NSMutableString *report=[NSMutableString stringWithFormat:@"IFM v0.3\nController: %@\nList: %@\nDelegate: %@\nItems: %ld\nHeight: %.0f\nOffset: %.0f\nInverted: %d\nSpinner: %d\n",NSStringFromClass(vc.class),NSStringFromClass(s.class),NSStringFromClass([s.delegate class]),(long)IFMMessageItemCount(s),s.contentSize.height,s.contentOffset.y,Inverted(s,vc.view),IFMVisibleLoading(s,vc.view)];
    IFMDescribeMethods(report,vc);IFMDescribeMethods(report,s.delegate);
    if([s isKindOfClass:UICollectionView.class])IFMDescribeMethods(report,[(UICollectionView *)s dataSource]);
    if([s isKindOfClass:UITableView.class])IFMDescribeMethods(report,[(UITableView *)s dataSource]);
    for(UIViewController *child in vc.childViewControllers)IFMDescribeMethods(report,child);
    IFMDescribePaginationClasses(report);
    UIAlertController *alert=[UIAlertController alertControllerWithTitle:@"InstaFirstMessage diagnostics" message:@"Technical report ready. Copy it to share class and method names only." preferredStyle:UIAlertControllerStyleAlert];
    [alert addAction:[UIAlertAction actionWithTitle:@"Copy report" style:UIAlertActionStyleDefault handler:^(__unused UIAlertAction *action){UIPasteboard.generalPasteboard.string=report;}]];
    [alert addAction:[UIAlertAction actionWithTitle:@"Close" style:UIAlertActionStyleCancel handler:nil]];
    [vc presentViewController:alert animated:YES completion:nil];
}
-(void)pan:(UIPanGestureRecognizer *)pan{
    if(self.running&&pan.state==UIGestureRecognizerStateBegan)[self finish:@"Stopped by touch"];
}
-(void)schedule:(NSUInteger)token delay:(NSTimeInterval)delay{
    __weak IFMSession *weak=self;
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW,(int64_t)(delay*NSEC_PER_SEC)),dispatch_get_main_queue(),^{[weak tick:token];});
}
-(void)tick:(NSUInteger)token{
    if(!self.running||self.generation!=token)return;
    UIViewController *vc=self.controller;UIScrollView *s=self.list;
    if(!self.visible||!s||!vc.isViewLoaded||!vc.view.window||!IsVisible(s,vc.view)||UIApplication.sharedApplication.applicationState!=UIApplicationStateActive){[self finish:@"Stopped"];return;}
    NSTimeInterval now=CACurrentMediaTime();
    if(now-self.started>=kRunLimit){[self finish:@"Time limit — tap to continue"];return;}
    CGFloat height=s.contentSize.height;NSInteger count=IFMMessageItemCount(s);
    if(fabs(s.bounds.size.width-self.lastWidth)>2||Inverted(s,vc.view)!=self.reverse){[self finish:@"Layout changed — retry"];return;}
    BOOL changed=fabs(height-self.lastHeight)>8||count!=self.lastCount;
    BOOL grown=height>self.lastHeight+8||count>self.lastCount;
    if(changed){
        self.lastHeight=height;self.lastCount=count;
        if(grown){self.lastGrowth=now;self.changes++;self.nudges=0;self.nudging=NO;self.edgeSince=0;}
    }
    CGFloat low=Low(s),high=High(s),edge=self.reverse?high:low,away=self.reverse?-1:1;
    CGPoint p=s.contentOffset;
    CGFloat distance=fabs(p.y-edge);
    // Never let a visible spinner prevent advancing to newly inserted messages.
    if(distance>5){
        self.edgeSince=0;
        if(now-self.lastMove>=kTick){
            p.y=edge;[s setContentOffset:p animated:NO];self.lastMove=now;
        }
        self.status.text=[NSString stringWithFormat:@"Jumping older · %lu",(unsigned long)self.changes];
        [self schedule:token delay:kTick];return;
    }
    if(self.edgeSince==0)self.edgeSince=now;
    NSTimeInterval idle=now-self.edgeSince;
    BOOL loading=IFMVisibleLoading(s,vc.view);
    if(self.wasLoading&&!loading){self.lastGrowth=now;}
    self.wasLoading=loading;
    self.status.text=[NSString stringWithFormat:@"%@ · %lu · %lus",loading?@"Fetching":@"At edge",(unsigned long)self.changes,(unsigned long)idle];
    if(idle>=(loading?90.0:kIdleLimit)){
        [self finish:loading?@"Instagram did not return a page":@"No older page returned — retry"];return;
    }
    // Only retry the threshold when the app is not visibly fetching.
    // A stale spinner is not a reliable end-of-history signal.
    NSTimeInterval retryDelay=self.nudges==0?2.0:(self.nudges==1?5.0:10.0);
    if(!loading&&high-low>70&&self.nudges<3&&now-self.lastMove>=retryDelay){
        p.y=edge+away*MIN(high-low,MAX(100,s.bounds.size.height*.55));
        self.nudges++;self.lastMove=now;
        [s setContentOffset:p animated:NO];
        [self schedule:token delay:.20];return;
    }
    [self schedule:token delay:kTick];
}
-(void)finish:(NSString *)message{
    self.running=NO;self.generation++;
    [self.list.panGestureRecognizer removeTarget:self action:@selector(pan:)];self.list=nil;
    [self.button setImage:[UIImage systemImageNamed:@"arrow.up.to.line"] forState:UIControlStateNormal];
    self.button.accessibilityLabel=@"Go to oldest messages";
    self.status.text=message;self.status.hidden=!self.visible;
    NSUInteger token=self.generation;__weak IFMSession *weak=self;
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW,4*NSEC_PER_SEC),dispatch_get_main_queue(),^{IFMSession *session=weak;if(session&&session.generation==token&&!session.running)session.status.hidden=YES;});
}
@end

static IFMSession *Session(UIViewController *vc,BOOL create){
    IFMSession *s=objc_getAssociatedObject(vc,&kSession);
    if(!s&&create){s=[[IFMSession alloc]initWithController:vc];objc_setAssociatedObject(vc,&kSession,s,OBJC_ASSOCIATION_RETAIN_NONATOMIC);}return s;
}
static void (*origAppear)(id,SEL,BOOL),(*origDisappear)(id,SEL,BOOL);
static void (*origLayout)(id,SEL);
static void Appear(UIViewController *vc,SEL cmd,BOOL animated){origAppear(vc,cmd,animated);IFMSession *s=Session(vc,YES);s.visible=YES;[s layout];}
static void Layout(UIViewController *vc,SEL cmd){origLayout(vc,cmd);[Session(vc,NO) layout];}
static void Disappear(UIViewController *vc,SEL cmd,BOOL animated){
    IFMSession *s=Session(vc,NO);s.visible=NO;if(s.running)[s finish:@"Stopped"];s.status.hidden=YES;s.button.hidden=YES;origDisappear(vc,cmd,animated);
}
static IMP Hook(Class c,SEL sel,IMP replacement){
    Method m=class_getInstanceMethod(c,sel);if(!m)return NULL;
    IMP original=method_getImplementation(m);
    if(!class_addMethod(c,sel,replacement,method_getTypeEncoding(m)))class_replaceMethod(c,sel,replacement,method_getTypeEncoding(m));return original;
}
static void Install(NSUInteger tries){
    static BOOL installed=NO;if(installed)return;
    Class c=NSClassFromString(@"IGDirectThreadViewController");
    if(!c){if(tries<60)dispatch_after(dispatch_time(DISPATCH_TIME_NOW,NSEC_PER_SEC),dispatch_get_main_queue(),^{Install(tries+1);});return;}
    if(![c isSubclassOfClass:UIViewController.class])return;
    origAppear=(void (*)(id,SEL,BOOL))Hook(c,@selector(viewDidAppear:),(IMP)Appear);
    origLayout=(void (*)(id,SEL))Hook(c,@selector(viewDidLayoutSubviews),(IMP)Layout);
    origDisappear=(void (*)(id,SEL,BOOL))Hook(c,@selector(viewWillDisappear:),(IMP)Disappear);
    installed=YES;
}
__attribute__((constructor))static void IFMEntry(void){dispatch_async(dispatch_get_main_queue(),^{Install(0);});}
